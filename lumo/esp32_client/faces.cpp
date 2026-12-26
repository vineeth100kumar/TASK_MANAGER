#include <Arduino.h>
#include <math.h>
#include "faces.h"
#include "screens.h"
#include "display.h"
#include "aa_text.h"
#include "aa_fonts.h"
#include "anim.h"
#include "draw.h"

// The clock faces draw on the card (display.h, fitCard): the window's rows
// and full width, or with the Even Frame on, a smaller card inside a black
// frame. FX/FY map a column/row of the 320x216 design into it; with the frame
// off they match the old window mapping exactly.
static inline int FX(int x) { FitCard c = fitCard(); return c.x + (x * c.w + 160) / 320; }
static inline int FY(int y) { FitCard c = fitCard(); return c.y + (y * c.h + 108) / 216; }
static inline bool framed() { return screenFit.frame; }
// On the card every face but Nightstand (black) takes one charcoal, and hairlines lift to stay visible.
static inline uint16_t cardBg(uint16_t own) { return framed() ? aaRGB(28, 30, 36) : own; }
static inline uint8_t lift() { return framed() ? 20 : 0; }

// The island (below, 2.15) covers the details column while it is big.
static bool detailsHidden = false;
static bool detailsDirty  = false;   // the column is free again: draw it
static bool islandDirty   = false;   // a face drew over the island: paint it again
static float faceK        = 1.0f;    // the face's brightness, for the island's colours
static void islandReset();
void faceIslandShape(AASurface& sf);        // also painted by faces_horizon.cpp
void horizonPaint(AASurface& sf, const void*);   // faces_horizon.cpp

// The depth face draws as Monolith until the Pi's picture arrives.
bool faceIsPremium(ClockStyle style) { return style >= CLOCK_MONOLITH && style <= CLOCK_HORIZON; }
static ClockStyle drawnStyle(ClockStyle style) { return style == CLOCK_DEPTH ? CLOCK_MONOLITH : style; }
// While a sunrise runs every face draws as Horizon (faceTick).
static ClockStyle curStyle = CLOCK_MONOLITH;

static bool  needAll    = true;
static int   lastMinute = -1;
static int   lastSecond = -1;
static float lastDim    = -1;

// Animations: when the clock screen opens the faces fade in (the Dial's hands
// spin into place instead; Horizon just appears), and each has its own way of
// turning a minute over. prevH/prevM are the time being animated away from.
static const unsigned long ENTER_MS = 650;
static unsigned long enterMs = 0, transMs = 0;
static bool  entryDone = true, transDone = true;
static int   shownH = -1, shownM = -1, prevH = -1, prevM = -1;

struct FaceAnim {
  float k;          // brightness: the day phase times the fade-in
  bool  all;        // redraw every band
  bool  timeBand;   // redraw the time (a minute is turning over)
  float tr;         // 0..1 through the minute's turn-over (1 when idle)
};

void faceReset() {
  islandReset();
  horizonReset();
  needAll = true;
  enterMs = millis();
  entryDone = false;
  transMs = 0;
  transDone = true;
  shownH = shownM = -1;
}

static unsigned long turnMs(ClockStyle st) {
  switch (st) {
    case CLOCK_MONOLITH:   return 560;
    case CLOCK_STACKED:    return 520;
    case CLOCK_NIGHTSTAND: return 1200;
    default:               return 0;     // the Dial's hands simply move on; Horizon redraws
  }
}

// ------------------------------------------------------------- words

static const char* fullName(const char* abbr, const char* const* table, int n) {
  for (int i = 0; i < n; i++) if (strncasecmp(abbr, table[i], 3) == 0) return table[i];
  return abbr;
}
static const char* const DAYS[]   = { "Sunday", "Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday" };
static const char* const MONTHS[] = { "January", "February", "March", "April", "May", "June", "July",
                                      "August", "September", "October", "November", "December" };

static void upper(char* p) { for (; *p; p++) *p = toupper(*p); }

// The Pi sends "Sun" and "05 Oct"; split that into "5" and "Oct".
static void dateParts(const LumoState& s, char* day, size_t dn, char* mon, size_t mn) {
  const char* d = s.date;
  while (*d == '0') d++;
  const char* sp = strchr(d, ' ');
  size_t len = sp ? (size_t)(sp - d) : strlen(d);
  snprintf(day, dn, "%.*s", (int)len, d);
  snprintf(mon, mn, "%s", sp ? sp + 1 : "");
}

static void hourText(const LumoState& s, int h, char* buf, size_t n) {
  if (s.hour24) snprintf(buf, n, "%02d", h);
  else snprintf(buf, n, "%d", h % 12 == 0 ? 12 : h % 12);
}

static void alarmText(const LumoState& s, char* buf, size_t n, bool ampm) {
  char hs[4];
  hourText(s, s.alarm_h, hs, sizeof(hs));
  if (!s.hour24 && ampm) snprintf(buf, n, "%s:%02d %s", hs, s.alarm_m, s.alarm_h >= 12 ? "PM" : "AM");
  else snprintf(buf, n, "%s:%02d", hs, s.alarm_m);
}

static void conditionText(const LumoState& s, char* buf, size_t n) {
  snprintf(buf, n, "%s", s.weather_icon);
  for (char* p = buf; *p; p++) if (*p == '_' || *p == '-') *p = ' ';
  buf[0] = toupper(buf[0]);
}

// "London 09:50" when Sage has set a second time zone.
static bool zone2Text(const LumoState& s, const ClockNow& c, char* buf, size_t n) {
  if (!s.zone2[0]) return false;
  int mins = ((c.h * 60 + c.m + s.zone2_offset) % 1440 + 1440) % 1440;
  char hs[4];
  hourText(s, mins / 60, hs, sizeof(hs));
  snprintf(buf, n, "%s %s:%02d", s.zone2, hs, mins % 60);
  return true;
}

// Cuts `buf` at a word (or a letter) so it fits in `maxW` pixels.
static void fitText(char* buf, const AAFont& f, int maxW) {
  while (buf[0] && aaTextWidth(f, buf) > maxW) {
    char* sp = strrchr(buf, ' ');
    if (sp && sp != buf) *sp = '\0';
    else buf[strlen(buf) - 1] = '\0';
  }
}

// A full-width strip around one line of text, ready to draw into.
static bool band(AASurface& sf, int x0, int x1, int baseline, const AAFont& f, uint16_t bg) {
  return aaBegin(sf, x0, baseline - f.ascent - 1, x1 - x0, f.ascent + f.descent + 3, bg);
}

// ------------------------------------------------------------- Monolith
// One large, light time; the date above and weather and alarm below whisper.

static const uint16_t MONO_BG = 0x0841;   // (8,9,11)

// The minute turns over as a cross-fade through the background.
static void monolith(const LumoState& s, const ClockNow& c, const FaceAnim& a) {
  float k = a.k;
  bool minute = a.all;
  uint16_t bg = cardBg(MONO_BG);
  uint16_t mute = aaRGB(120, 124, 130, k), acc = aaRGB(214, 170, 110, k);
  AASurface sf;
  char buf[48], hs[4], ms[8], day[4], mon[8];

  if (minute) {
    dateParts(s, day, sizeof(day), mon, sizeof(mon));
    snprintf(buf, sizeof(buf), "%s  %s %s", fullName(s.weekday, DAYS, 7), day, fullName(mon, MONTHS, 12));
    upper(buf);
    if (band(sf, FX(0), FX(320), FY(34), AA_CAPS9, bg)) {
      aaTextCentered(sf, FX(160), FY(34), buf, AA_CAPS9, mute, 2);
      aaEnd(sf);
    }

  }

  if (a.all || a.timeBand) {
    bool old = a.tr < 0.5f && prevM >= 0;
    float fk = a.tr >= 1 ? 1.0f : easeInOutCubic(old ? 1 - a.tr * 2 : a.tr * 2 - 1);
    hourText(s, old ? prevH : c.h, hs, sizeof(hs));
    snprintf(ms, sizeof(ms), "%02d", old ? prevM : c.m);
    snprintf(buf, sizeof(buf), "%s:%s", hs, ms);
    if (band(sf, FX(0), FX(320), FY(130), AA_MONO_TIME, bg)) {
      aaTextCentered(sf, FX(160), FY(130), buf, AA_MONO_TIME, aaRGB(238, 236, 230, k * fk));
      aaEnd(sf);
    }
  }

  if (minute) {
    if (band(sf, FX(0), FX(320), FY(190), AA_BODY11, bg)) {
      if (!zone2Text(s, c, buf, sizeof(buf))) {
        char cond[16];
        conditionText(s, cond, sizeof(cond));
        snprintf(buf, sizeof(buf), "%.0f\x7F  %s", s.temp_c, cond);
      }
      fitText(buf, AA_BODY11, 100);
      aaText(sf, FX(70), FY(190), buf, AA_BODY11, mute);
      if (s.alarm_set) {
        char a[16], line[24];
        alarmText(s, a, sizeof(a), false);
        snprintf(line, sizeof(line), "Alarm %s", a);
        aaTextRight(sf, FX(250), FY(190), line, AA_BODY11, acc);
      }
      aaEnd(sf);
    }
  }

  // Seconds: a dot travelling along a hairline.
  int y = FY(160);
  if (aaBegin(sf, FX(64), y - 4, FX(256) - FX(64), 9, bg)) {
    if (s.show_seconds && c.synced) {
      aaLine(sf, FX(70), y + 0.5f, FX(250), y + 0.5f, 1.0f, aaRGB(40 + lift(), 42 + lift(), 46 + lift(), k));
      aaDisc(sf, FX(70) + (FX(250) - FX(70)) * (c.s + c.secFrac) / 60.0f, y + 0.5f, 2.3f, acc);
    }
    aaEnd(sf);
  }
}

// ------------------------------------------------------------- Stacked
// Hours over minutes, big and bold, with a column of details on the right.

// True black, framed or not (2.24): the panel shows the most contrast against
// black, so the digits look as bright as the update screen's white. On the
// Even Frame a hairline keeps the card's shape (see faceTickInner).
static const uint16_t STACK_BG = 0x0000;
static const uint16_t STACK_EDGE = 0x31A7;   // (48,52,56): the card's hairline
// No night dimming on Stacked (2.24.1): it stays at full brightness all day.
static float stackedK(float) { return 1.0f; }

// The minute turns over by rolling: the old number slides up and out as the
// new one rises in behind it (the hour too, when it changes).
static void rollText(AASurface& sf, int x, int base, int travel, const char* from, const char* to,
                     float tr, const AAFont& f, uint16_t col) {
  if (tr >= 1 || !strcmp(from, to)) { aaText(sf, x, base, to, f, col); return; }
  float e = easeInOutCubic(tr);
  int d = (int)(e * travel + 0.5f);
  aaText(sf, x, base - d, from, f, col);
  aaText(sf, x, base - d + travel, to, f, col);
}

static void stacked(const LumoState& s, const ClockNow& c, const FaceAnim& a) {
  if (!a.all && !a.timeBand) return;
  float k = a.k;
  uint16_t bg = STACK_BG;
  uint16_t ink = aaRGB(255, 255, 255, k), acc = aaRGB(255, 166, 72, k), mute = aaRGB(172, 176, 184, k);
  uint16_t rule = aaRGB(56, 60, 66, k);
  AASurface sf;
  char buf[32], hs[4], ms[8];

  char phs[4], pms[8];
  hourText(s, c.h, hs, sizeof(hs));
  snprintf(ms, sizeof(ms), "%02d", c.m);
  hourText(s, prevH >= 0 ? prevH : c.h, phs, sizeof(phs));
  snprintf(pms, sizeof(pms), "%02d", prevM >= 0 ? prevM : c.m);
  int top = FY(14), base = FY(94);
  int hBandH = base + AA_STACK_TIME.descent + 3 - top;
  if ((a.all || strcmp(phs, hs)) && aaBegin(sf, FX(0), top, FX(186) - FX(0), hBandH, bg)) {
    rollText(sf, FX(18), base, hBandH, phs, hs, a.tr, AA_STACK_TIME, ink);
    int x = FX(18) + aaTextWidth(AA_STACK_TIME, hs);
    if (!s.hour24) aaText(sf, x + 8, FY(28), c.h >= 12 ? "PM" : "AM", AA_SEMI11, mute);
    aaEnd(sf);
  }
  if (band(sf, FX(0), FX(186), FY(194), AA_STACK_TIME, bg)) {
    rollText(sf, FX(18), FY(194), sf.h, pms, ms, a.tr, AA_STACK_TIME, acc);
    aaEnd(sf);
  }

  if (!a.all || detailsHidden) return;        // (the island is covering the column)
  // The details column.
  const int x = FX(196), right = FX(304);
  if (!aaBegin(sf, FX(186), FY(26), FX(320) - FX(186), FY(196) - FY(26), bg)) return;
  char day[4], mon[8];
  dateParts(s, day, sizeof(day), mon, sizeof(mon));
  snprintf(buf, sizeof(buf), "%s", s.weekday);
  upper(buf);
  aaText(sf, x, FY(44), buf, AA_SEMI11, mute, 2);
  snprintf(buf, sizeof(buf), "%s %s", day, mon);
  aaText(sf, x, FY(69), buf, AA_DISP20, ink);
  aaLine(sf, x, FY(86) + 0.5f, right, FY(86) + 0.5f, 1.0f, rule);

  if (zone2Text(s, c, buf, sizeof(buf))) {
    char* sp = strrchr(buf, ' ');               // "London 09:50": time big, place small
    if (sp) { *sp = '\0'; aaText(sf, x, FY(113), sp + 1, AA_DISP20, ink); }
    fitText(buf, AA_BODY11, right - x);
    aaText(sf, x, FY(130), buf, AA_BODY11, mute);
  } else {
    snprintf(buf, sizeof(buf), "%.0f\x7F", s.temp_c);
    aaText(sf, x, FY(113), buf, AA_DISP20, ink);
    conditionText(s, buf, sizeof(buf));
    fitText(buf, AA_BODY11, right - x);
    aaText(sf, x, FY(130), buf, AA_BODY11, mute);
  }
  aaLine(sf, x, FY(146) + 0.5f, right, FY(146) + 0.5f, 1.0f, rule);

  if (s.alarm_set) {
    aaDisc(sf, x + 3, FY(162), 3, acc);
    alarmText(s, buf, sizeof(buf), true);
    aaText(sf, x + 12, FY(167), buf, AA_DISP14, ink);
    aaText(sf, x + 12, FY(184), "Alarm", AA_BODY11, mute);
  }
  aaEnd(sf);
}

// ------------------------------------------------------------- Nightstand
// Warm amber digits with a soft glow, and nothing else that could keep you up.

static const uint16_t NIGHT_BG = 0x0000;  // (5,3,2) rounds to black on the panel

// The minute turns over slowly, like a filament: the digits sink to an ember
// and the glow lingers a moment longer, then the new time warms back up.
static void nightstand(const LumoState& s, const ClockNow& c, const FaceAnim& a) {
  if (!a.all && !a.timeBand) return;
  float k = a.k;
  bool minute = a.all;
  uint16_t bg = NIGHT_BG;
  uint16_t info = aaRGB(150, 88, 40, k);
  AASurface sf;
  char buf[24], hs[4];

  bool old = a.tr < 0.45f && prevM >= 0;
  float ink = 1.0f, halo = 1.0f;
  if (a.tr < 1) {
    float u = old ? a.tr / 0.45f : (a.tr - 0.45f) / 0.55f;
    ink  = old ? 1 - easeInOutCubic(u) : easeInOutCubic(u);
    halo = old ? 1 - 0.7f * easeInOutCubic(u) : 0.3f + 0.7f * easeOutCubic(u);
    ink  = 0.08f + 0.92f * ink;                  // never quite out: an ember
  }
  hourText(s, old ? prevH : c.h, hs, sizeof(hs));
  snprintf(buf, sizeof(buf), "%s:%02d", hs, old ? prevM : c.m);
  const AAFont& f = AA_NIGHT_TIME;
  int base = FY(136), pad = f.glowPad;
  int top = base - f.ascent - pad - 1;
  if (aaBegin(sf, FX(0), top, FX(320) - FX(0), f.ascent + f.descent + 2 * pad + 3, bg)) {
    int x = FX(160) - aaTextWidth(f, buf) / 2;
    aaGlow(sf, x, base, buf, f, aaRGB(190, 85, 25, k * halo), 210);
    aaText(sf, x, base, buf, f, aaRGB(255, 150, 60, k * ink));
    aaEnd(sf);
  }

  if (minute && band(sf, FX(0), FX(320), FY(170), AA_BODY11, bg)) {
    char day[4], mon[8], date[24];
    dateParts(s, day, sizeof(day), mon, sizeof(mon));
    snprintf(date, sizeof(date), "%s %s %s", s.weekday, day, mon);
    if (s.alarm_set) {
      char a[12], line[20];
      alarmText(s, a, sizeof(a), false);
      snprintf(line, sizeof(line), "Alarm %s", a);
      int gap = 26, w = aaTextWidth(AA_BODY11, date) + gap + aaTextWidth(AA_BODY11, line);
      int x = aaText(sf, FX(160) - w / 2, FY(170), date, AA_BODY11, info);
      aaDisc(sf, x + gap / 2.0f, FY(170) - 3.5f, 1.3f, info);
      aaText(sf, x + gap, FY(170), line, AA_BODY11, info);
    } else {
      aaTextCentered(sf, FX(160), FY(170), date, AA_BODY11, info);
    }
    aaEnd(sf);
  }
}

// ------------------------------------------------------------- Dial
// A watch dial on the card, with the day, weather, next event and alarm in a
// column beside it. The second hand glides, so only the small tiles the moving
// hands touch are painted again. Everything is painted by dialPaint from the
// same numbers, in whole-number maths, so a tile is exactly what a full redraw
// would put there.

// A convex shape as its edges, d = a*x + b*y + c (1/4096 px, plus half a
// pixel): a pixel is covered by how far inside the nearest edge it is.
struct Shape { int16_t a[5], b[5]; int32_t c[5]; int16_t x0, y0, x1, y1; uint8_t n; };

static void shapeSet(Shape& s, const float (*p)[2], int n) {
  memset(&s, 0, sizeof(s));
  float area = 0, lx = p[0][0], hx = lx, ly = p[0][1], hy = ly;
  for (int i = 0; i < n; i++) {
    const float* a = p[i]; const float* b = p[(i + 1) % n];
    area += a[0] * b[1] - b[0] * a[1];
    lx = fminf(lx, a[0]); hx = fmaxf(hx, a[0]); ly = fminf(ly, a[1]); hy = fmaxf(hy, a[1]);
  }
  for (int i = 0; i < n; i++) {
    const float* a = p[i]; const float* b = p[(i + 1) % n];
    float dx = b[0] - a[0], dy = b[1] - a[1], len = sqrtf(dx * dx + dy * dy);
    if (len < 0.001f) continue;
    float k = (area > 0 ? 4096 : -4096) / len, ex = -dy * k, ey = dx * k;
    s.a[s.n] = lroundf(ex); s.b[s.n] = lroundf(ey);
    s.c[s.n] = lroundf(ex * (0.5f - a[0]) + ey * (0.5f - a[1])) + 2048;
    s.n++;
  }
  s.x0 = (int)floorf(lx) - 1; s.x1 = (int)ceilf(hx) + 1;
  s.y0 = (int)floorf(ly) - 1; s.y1 = (int)ceilf(hy) + 1;
}

static void shapePaint(AASurface& sf, const Shape& s, uint16_t color, uint8_t alpha = 255) {
  int x0 = max((int)s.x0, (int)sf.x), x1 = min((int)s.x1, sf.x + sf.w - 1);
  int y0 = max((int)s.y0, (int)sf.y), y1 = min((int)s.y1, sf.y + sf.h - 1);
  if (!s.n || x0 > x1) return;
  for (int y = y0; y <= y1; y++) {
    int32_t e[5];
    for (int i = 0; i < s.n; i++) e[i] = s.a[i] * x0 + s.b[i] * y + s.c[i];
    uint16_t* p = &sf.buf[(y - sf.y) * sf.w + (x0 - sf.x)];
    for (int x = x0; x <= x1; x++, p++) {
      int32_t m = e[0];
      for (int i = 1; i < s.n; i++) if (e[i] < m) m = e[i];
      for (int i = 0; i < s.n; i++) e[i] += s.a[i];
      if (m <= 0) continue;
      int cov = m >= 4096 ? 255 : m >> 4;
      *p = aaMix(*p, color, (cov * (alpha + 1)) >> 8);
    }
  }
}

// Whether the shape can paint a pixel of the rectangle (corners inclusive).
static bool shapeHits(const Shape& s, int x0, int y0, int x1, int y1) {
  x0 = max(x0, (int)s.x0); x1 = min(x1, (int)s.x1);
  y0 = max(y0, (int)s.y0); y1 = min(y1, (int)s.y1);
  if (!s.n || x0 > x1 || y0 > y1) return false;
  for (int i = 0; i < s.n; i++)
    if (s.a[i] * (s.a[i] > 0 ? x1 : x0) + s.b[i] * (s.b[i] > 0 ? y1 : y0) + s.c[i] <= 0) return false;
  return true;
}

// A straight bar from r0 to r1 out along `turns`, and a tapered watch hand.
static void shapeBar(Shape& s, float cx, float cy, float turns, float r0, float r1, float w) {
  float a = turns * 6.2831853f, x = sinf(a), y = -cosf(a), nx = -y * w / 2, ny = x * w / 2;
  const float p[4][2] = { { cx + x * r0 + nx, cy + y * r0 + ny }, { cx + x * r1 + nx, cy + y * r1 + ny },
                          { cx + x * r1 - nx, cy + y * r1 - ny }, { cx + x * r0 - nx, cy + y * r0 - ny } };
  shapeSet(s, p, 4);
}

static void shapeHand(Shape& s, float cx, float cy, float turns, float len, float tail, float w0, float w1) {
  float a = turns * 6.2831853f, x = sinf(a), y = -cosf(a), nx = -y, ny = x, sh = len - w1 / 2;
  const float p[5][2] = { { cx - x * tail + nx * w0 / 2, cy - y * tail + ny * w0 / 2 },
                          { cx + x * sh + nx * w1 / 2, cy + y * sh + ny * w1 / 2 },
                          { cx + x * len, cy + y * len },
                          { cx + x * sh - nx * w1 / 2, cy + y * sh - ny * w1 / 2 },
                          { cx - x * tail - nx * w0 / 2, cy - y * tail - ny * w0 / 2 } };
  shapeSet(s, p, 5);
}

static uint32_t isqrt32(uint32_t v) {
  uint32_t r = 0, bit = 1UL << 30;
  while (bit > v) bit >>= 2;
  for (; bit; bit >>= 2) {
    if (v >= r + bit) { v -= r + bit; r = (r >> 1) + bit; }
    else r >>= 1;
  }
  return r;
}

// A small disc on a pixel corner, r16 in 1/16 px.
static void hubDisc(AASurface& sf, int cx, int cy, int r16, uint16_t color) {
  int r = r16 / 16 + 1;
  for (int y = max(cy - r, (int)sf.y); y < min(cy + r, sf.y + sf.h); y++)
    for (int x = max(cx - r, (int)sf.x); x < min(cx + r, sf.x + sf.w); x++) {
      int dx = 2 * (x - cx) + 1, dy = 2 * (y - cy) + 1;
      int cov = (r16 + 8 - (int)isqrt32((dx * dx + dy * dy) * 64)) * 16;
      if (cov <= 0) continue;
      uint16_t* p = &sf.buf[(y - sf.y) * sf.w + (x - sf.x)];
      *p = aaMix(*p, color, cov > 255 ? 255 : cov);
    }
}

// What the column says, worked out once so every strip reads the same.
struct DialColumn {
  char weekday[10], date[12], temp[8], place[16], placeTime[10], next[14], title[40], alarm[12];
  char icon[12];
  bool hidden;                               // the island is covering it
};

static const int DIAL_TILE = 12, DIAL_HANDS = 6;   // hands: two shadows, hour, minute, second shadow, second
static Shape      dialTicks[60], dialHands[DIAL_HANDS];
static DialColumn dialCol;
static float      dialK = -1;
static int        dialOX, dialOY, dialCX, dialCY, dialR, dialColX;
static uint32_t   dialKey[4];

// The disc: darker towards the rim and the foot, with a thin ring round it.
static void dialDish(AASurface& sf) {
  static uint16_t root[257];                 // sqrt(i / 256) * 256
  if (!root[256]) for (int i = 0; i <= 256; i++) root[i] = (uint16_t)(sqrtf(i / 256.0f) * 256 + 0.5f);
  const Rgb8 near_ = { 34, 37, 44 }, far_ = { 9, 10, 13 };
  const uint16_t ring = aaRGB(74, 79, 90, dialK);
  const FitCard c = screenCard();
  const int R = dialR, inner = 4 * (R - 2) * (R - 2), outer = 4 * (R + 2) * (R + 2);
  const uint32_t inv = (256UL << 16) / (4 * R * R);
  for (int y = max(dialCY - R - 2, (int)sf.y); y < min(dialCY + R + 2, sf.y + sf.h); y++) {
    int dy = 2 * (y - dialCY) + 1;
    if (dy * dy >= outer) continue;
    int half = isqrt32(outer - dy * dy) / 2 + 1;
    int xa = max(dialCX - half, (int)sf.x), xb = min(dialCX + half, sf.x + sf.w - 1);
    Rgb8 bg = rgbMix(CARD_TOP, CARD_BOTTOM, constrain((y - c.y) * 256 / c.h, 0, 256));
    int down = dy * 23 / R;                  // 0.18 of the way, top to bottom
    uint16_t* row = &sf.buf[(y - sf.y) * sf.w - sf.x];
    for (int x = xa; x <= xb; x++) {
      int dx = 2 * (x - dialCX) + 1, d2 = dx * dx + dy * dy;   // (2 x distance) squared
      if (d2 >= outer) continue;
      int t = constrain((int)root[min((uint32_t)256, (uint32_t)(d2 * inv) >> 16)] + down, 0, 256);
      Rgb8 f = rgbMix(near_, far_, t);
      if (d2 <= inner) { row[x] = ditherRGB(f, x, y); continue; }
      int d = isqrt32(d2 * 4096) / 8;        // the distance in 1/16 px
      f = rgbMix(f, bg, constrain((d - 16 * R + 8) * 16, 0, 256));
      uint16_t px = ditherRGB(f, x, y);
      int cov = (10 + 8 - abs(d - 16 * R)) * 16;             // 1.3 px wide
      row[x] = cov > 0 ? aaMix(px, ring, cov > 255 ? 255 : cov) : px;
    }
  }
}

static void dialIcon(AASurface& sf, int x, int y, const char* icon) {
  uint16_t sun = aaRGB(255, 190, 70, dialK), cloud = aaRGB(170, 178, 192, dialK), wet = aaRGB(110, 170, 240, dialK);
  Shape ray;
  if (!strcmp(icon, "clear")) {
    aaDisc(sf, x, y, 5.5f, sun);
    for (int i = 0; i < 8; i++) { shapeBar(ray, x, y, i / 8.0f, 8, 10.5f, 1.7f); shapePaint(sf, ray, sun); }
    return;
  }
  int cy = !strcmp(icon, "cloudy") ? y + 2 : y - 2;
  aaDisc(sf, x - 4, cy, 4, cloud);
  aaDisc(sf, x + 1, cy - 3, 5.5f, cloud);
  aaDisc(sf, x + 6, cy + 1, 3.5f, cloud);
  aaRoundRect(sf, x - 8, cy, 17.5f, 5, 2.5f, cloud);
  if (!strcmp(icon, "rain")) {
    for (int i = -1; i <= 1; i++) { shapeBar(ray, x + i * 5 + 1, cy + 6, 0.56f, 0, 5, 1.6f); shapePaint(sf, ray, wet); }
  } else if (!strcmp(icon, "snow")) {
    for (int i = -1; i <= 1; i++) aaDisc(sf, x + i * 5, cy + 9 - (i ? 0 : -1.5f), 1.4f, cloud);
  } else if (!strcmp(icon, "storm")) {
    shapeBar(ray, x + 2, cy + 5, 0.6f, 0, 5, 2.2f); shapePaint(sf, ray, sun);
    shapeBar(ray, x + 1, cy + 8, 0.56f, 0, 5, 1.6f); shapePaint(sf, ray, sun);
  }
}

static void dialColumn(AASurface& sf) {
  const DialColumn& t = dialCol;
  const int x = dialColX, y = dialOY, right = x + 76;
  if (t.hidden || sf.x + sf.w <= x - 2 || sf.x >= right + 2) return;
  float k = dialK;
  uint16_t ink = aaRGB(245, 243, 238, k), mute = aaRGB(146, 150, 160, k), orange = aaRGB(255, 122, 60, k);
  uint16_t amber = aaRGB(255, 166, 72, k), rule = aaRGB(56, 60, 70, k);
  auto line = [&](int ly) {
    for (int yy = max(ly, (int)sf.y); yy < min(ly + 1, sf.y + sf.h); yy++)
      for (int xx = max(x, (int)sf.x); xx < min(x + 72, sf.x + sf.w); xx++) sf.buf[(yy - sf.y) * sf.w + xx - sf.x] = rule;
  };
  aaText(sf, x, y + 31, t.weekday, AA_BODY11, mute);
  aaText(sf, x, y + 51, t.date, AA_DISP17, ink);
  line(y + 66);
  if (t.place[0]) {                          // a second time zone takes the weather's place
    aaText(sf, x, y + 84, t.place, AA_BODY11, mute);
    aaText(sf, x, y + 104, t.placeTime, AA_DISP17, ink);
  } else if (t.temp[0] && stripTouches(sf, y + 76, 28)) {
    dialIcon(sf, x + 9, y + 89, t.icon);
    aaText(sf, x + 24, y + 95, t.temp, AA_DISP17, ink);
  }
  if (t.next[0]) {
    line(y + 111);
    aaText(sf, x, y + 131, t.next, AA_SEMI11, orange);
    aaText(sf, x, y + 148, t.title, AA_BODY13, ink);
  }
  if (t.alarm[0]) {
    aaDisc(sf, x + 3, y + 178, 3, amber);
    aaText(sf, x + 12, y + 182, t.alarm, AA_BODY11, mute);
  }
}

static void dialPaint(AASurface& sf, const void*) {
  const FitCard c = screenCard();
  if (framed()) drawCard(sf);
  else drawGradient(sf, 0, c.y, 320, c.h, CARD_TOP, CARD_BOTTOM);
  float k = dialK;
  uint16_t ink = aaRGB(245, 243, 238, k), minor = aaRGB(98, 103, 114, k), orange = aaRGB(255, 122, 60, k);
  const int x1 = sf.x + sf.w - 1, y1 = sf.y + sf.h - 1;
  if (sf.x < dialCX + dialR + 2 && x1 >= dialCX - dialR - 2) {
    dialDish(sf);
    for (int i = 0; i < 60; i++) shapePaint(sf, dialTicks[i], i % 5 ? minor : ink);
    if (stripTouches(sf, dialCY - 43, 12))
      aaTextCentered(sf, dialCX, dialCY - 34, "LUMO", AA_CAPS9, aaRGB(120, 125, 136, k), 3);
    shapePaint(sf, dialHands[0], 0, 90);
    shapePaint(sf, dialHands[1], 0, 90);
    shapePaint(sf, dialHands[2], ink);
    shapePaint(sf, dialHands[3], ink);
    hubDisc(sf, dialCX, dialCY, 7 * 16, ink);
    shapePaint(sf, dialHands[4], 0, 77);
    shapePaint(sf, dialHands[5], orange);
    hubDisc(sf, dialCX, dialCY, 72, orange);
    hubDisc(sf, dialCX, dialCY, 26, aaRGB(20, 20, 24));
  }
  dialColumn(sf);
  faceIslandShape(sf);
}

static void dialLayout() {
  const FitCard c = screenCard();
  // With the island on the right edge the dial and the column give it room.
  const bool pull = framed() && screenFit.island;
  dialOX = c.x + (c.w - 292) / 2;
  dialOY = c.y + (c.h - 200) / 2;
  dialR  = min(pull ? 91 : 93, c.h / 2 - 7);
  dialCX = dialOX + (pull ? 93 : 101);
  dialCY = dialOY + 100;
  dialColX = dialOX + (pull ? 192 : 208);
  for (int i = 0; i < 60; i++) {
    bool major = i % 5 == 0;
    shapeBar(dialTicks[i], dialCX, dialCY, i / 60.0f, dialR - (major ? 15 : 7), dialR - 4, major ? 3.2f : 1.1f);
  }
}

static void dialWords(const LumoState& s, const ClockNow& c, DialColumn& t) {
  memset(&t, 0, sizeof(t));
  t.hidden = detailsHidden;
  char day[4], mon[8], buf[40], hs[4];
  dateParts(s, day, sizeof(day), mon, sizeof(mon));
  strlcpy(t.weekday, fullName(s.weekday, DAYS, 7), sizeof(t.weekday));
  snprintf(t.date, sizeof(t.date), "%s %s", day, mon);
  if (zone2Text(s, c, buf, sizeof(buf))) {
    char* sp = strrchr(buf, ' ');
    if (sp) { *sp = '\0'; strlcpy(t.placeTime, sp + 1, sizeof(t.placeTime)); }
    strlcpy(t.place, buf, sizeof(t.place));
    drawFit(t.place, sizeof(t.place), AA_BODY11, 76);
  } else if (s.temp_c != 0.0f || s.wx_day || s.sun_up >= 0) {      // no weather yet: nothing
    snprintf(t.temp, sizeof(t.temp), "%.0f\x7F", s.temp_c);
    strlcpy(t.icon, s.weather_icon, sizeof(t.icon));
  }
  if (s.next_set) {
    hourText(s, s.next_h, hs, sizeof(hs));
    snprintf(t.next, sizeof(t.next), "Next %s:%02d", hs, s.next_m);
    strlcpy(t.title, s.next_title, sizeof(t.title));
    drawFit(t.title, sizeof(t.title), AA_BODY13, 76);
  }
  if (s.alarm_set) alarmText(s, t.alarm, sizeof(t.alarm), true);
}

// Marks the tiles a shape paints into, one bit a tile, a word a row.
static void dialMark(const Shape& s, uint32_t* rows, int bx, int by, int n) {
  for (int ty = 0; ty * DIAL_TILE < n; ty++) {
    int y = by + ty * DIAL_TILE;
    if (y > s.y1 || y + DIAL_TILE <= s.y0) continue;
    for (int tx = 0; tx * DIAL_TILE < n; tx++) {
      int x = bx + tx * DIAL_TILE;
      if (shapeHits(s, x, y, x + DIAL_TILE - 1, y + DIAL_TILE - 1)) rows[ty] |= 1UL << tx;
    }
  }
}

// `enter` 0..1: when the clock screen opens the hands spin round from twelve.
static void dialDraw(const LumoState& s, const ClockNow& c, float k, float enter) {
  bool full = needAll || dialK < 0 || fabsf(k - dialK) > 0.03f;
  if (needAll) dialLayout();
  if (full) dialK = k;

  // Time moves in steps: the second hand by 1/20 s, the minute hand by 5 s.
  const bool sweep = s.show_seconds && c.synced;
  int sec = sweep ? c.s * 20 + min(19, (int)(c.secFrac * 20)) : 0;
  uint32_t key[4] = { (uint32_t)(c.h % 12 * 60 + c.m), (uint32_t)(c.m * 12 + sec / 100),
                      (uint32_t)(sweep ? sec + 1 : 0), (uint32_t)(enter * 1000) };
  uint32_t rows[20] = {0};
  const int bx = dialCX - dialR - 2, by = dialCY - dialR - 2, n = 2 * dialR + 5;
  if (full || memcmp(key, dialKey, sizeof(key))) {
    memcpy(dialKey, key, sizeof(key));
    float e = enter < 1 ? easeOutBack(enter) : 1.0f;
    float ht = e * key[0] / 720.0f, mt = e * key[1] / 720.0f, st = e * sec / 1200.0f, q = dialR / 93.0f;
    Shape now[DIAL_HANDS];
    shapeHand(now[0], dialCX + 2, dialCY + 4, ht, 50 * q, 0, 8, 5);
    shapeHand(now[1], dialCX + 2, dialCY + 4, mt, 76 * q, 0, 6, 3.5f);
    shapeHand(now[2], dialCX, dialCY, ht, 50 * q, 0, 8, 5.5f);
    shapeHand(now[3], dialCX, dialCY, mt, 77 * q, 0, 6, 3.6f);
    if (sweep) {
      shapeHand(now[4], dialCX + 2, dialCY + 4, st, 82 * q, 20, 2, 1.4f);
      shapeHand(now[5], dialCX, dialCY, st, 83 * q, 20, 2.4f, 1.5f);
    } else {
      memset(&now[4], 0, 2 * sizeof(Shape));
    }
    for (int i = 0; i < DIAL_HANDS; i++) {
      if (!memcmp(&now[i], &dialHands[i], sizeof(Shape))) continue;
      dialMark(dialHands[i], rows, bx, by, n);
      dialMark(now[i], rows, bx, by, n);
      dialHands[i] = now[i];
    }
  }

  // The column changes with its words (the minute, the weather, the island).
  DialColumn col;
  dialWords(s, c, col);
  bool words = memcmp(&col, &dialCol, sizeof(col)) != 0;
  dialCol = col;

  if (full) {
    const FitCard card = screenCard();
    if (needAll && framed()) {               // the frame only: the card is painted over what was there
      tft.fillRect(0, 0, 320, card.y, 0x0000);
      tft.fillRect(0, card.y + card.h, 320, 240 - card.y - card.h, 0x0000);
      tft.fillRect(0, card.y, card.x, card.h, 0x0000);
      tft.fillRect(card.x + card.w, card.y, 320 - card.x - card.w, card.h, 0x0000);
    } else if (needAll) {
      tft.fillRect(0, 0, 320, card.y, 0x0000);
      tft.fillRect(0, card.y + card.h, 320, 240 - card.y - card.h, 0x0000);
    }
    if (framed()) drawStrips(card.x, card.y, card.w, card.h, dialPaint, nullptr);
    else drawStrips(0, card.y, 320, card.h, dialPaint, nullptr);
    return;
  }
  // Tiles side by side go out as one piece.
  for (int ty = 0; ty * DIAL_TILE < n; ty++) {
    for (int tx = 0; rows[ty] >> tx; tx++) {
      if (!(rows[ty] >> tx & 1)) continue;
      int from = tx;
      while (rows[ty] >> (tx + 1) & 1) tx++;
      AASurface sf;
      if (!aaBegin(sf, bx + from * DIAL_TILE, by + ty * DIAL_TILE, min((tx + 1) * DIAL_TILE, n) - from * DIAL_TILE,
                   min(DIAL_TILE, n - ty * DIAL_TILE), 0)) return;
      dialPaint(sf, nullptr);
      aaEnd(sf);
    }
  }
  if (words) drawStrips(dialColX - 2, dialOY + 12, 80, 180, dialPaint, nullptr);
}

// ------------------------------------------------------------- driver

static uint16_t faceBg(ClockStyle st) {
  switch (st) {
    case CLOCK_STACKED:    return STACK_BG;
    case CLOCK_NIGHTSTAND: return NIGHT_BG;
    default:               return cardBg(MONO_BG);
  }
}

bool faceAnimating() { return !entryDone || !transDone; }

static void faceTickInner(const LumoState& s, const ClockNow& c) {
  static uint32_t nextDraw = 0;
  static int lastEnterStep = -1;
  unsigned long now = millis();
  float enter = entryDone ? 1.0f : animProgress(enterMs, now, ENTER_MS);
  const ClockStyle style = curStyle;
  // The Dial and Horizon paint the whole card themselves, with no fade: the
  // old picture stays until it is painted over.
  if (style == CLOCK_HORIZON) {
    faceK = 0.5f + 0.5f * clockPhase(c.minuteOfDay).level;
    horizonTick(s, c);
    entryDone = true; needAll = false;
    return;
  }
  if (style == CLOCK_DIAL) {
    if (!framePace(nextDraw, now, enter < 1 ? FRAME_FAST_MS : 50UL, needAll)) return;
    float k = 0.5f + 0.5f * clockPhase(c.minuteOfDay).level;
    dialDraw(s, c, k, enter);
    faceK = dialK;
    if (enter >= 1) entryDone = true;
    needAll = false; detailsDirty = false;
    return;
  }
  unsigned long turn = turnMs(style);
  bool turning = !transDone;
  bool animating = enter < 1 || turning;
  if (!framePace(nextDraw, now, animating ? FRAME_FAST_MS : 50UL, needAll)) return;
  // The fade-in redraws every band, so it moves in 24 visible steps and a
  // frame on the same step as the last is skipped (2.18).
  if (enter < 1 && !needAll && !turning) {
    int step = (int)(easeInOutCubic(enter) * 24 + 0.5f);
    if (step == lastEnterStep) return;
    lastEnterStep = step;
  } else if (enter >= 1) {
    lastEnterStep = -1;
  }

  // Same day-phase dimming as the classic clock: calm at night, never dark.
  float k = 0.5f + 0.5f * clockPhase(c.minuteOfDay).level;
  bool minute = needAll || detailsDirty || c.m != lastMinute || fabsf(k - lastDim) > 0.03f;
  bool second = minute || c.s != lastSecond;
  bool smooth = style == CLOCK_MONOLITH && s.show_seconds;   // the dot glides

  // A new minute (not the first one drawn) starts the face's turn-over.
  if (shownM >= 0 && c.m != shownM && turn && enter >= 1) {
    prevH = shownH; prevM = shownM;
    transMs = now;
    transDone = false;
    turning = true;
  }
  shownH = c.h; shownM = c.m;
  float tr = 1.0f;
  if (turning) {
    tr = animProgress(transMs, now, turn);
    if (tr >= 1) transDone = true;               // this frame draws the end state
  }
  if (!entryDone && enter >= 1) { entryDone = true; minute = true; }
  if (enter < 1) minute = true;
  if (!minute && !second && !smooth && !turning) return;

  detailsDirty = false;
  FaceAnim an;
  an.k = (style == CLOCK_STACKED ? stackedK(k) : k) * (enter >= 1 ? 1.0f : (int)(easeInOutCubic(enter) * 24 + 0.5f) / 24.0f);
  faceK = an.k;
  an.all = minute;
  an.timeBand = turning;
  an.tr = tr;

  if (needAll) {
    if (framed()) {
      FitCard card = fitCard();
      tft.fillScreen(0x0000);
      tft.fillRect(card.x, card.y, card.w, card.h, faceBg(style));
      // Stacked's card is black like the frame: a hairline just outside it
      // (left, top, bottom; the right is the glass) keeps its shape.
      if (style == CLOCK_STACKED) {
        tft.drawFastVLine(card.x - 1, card.y - 1, card.h + 2, STACK_EDGE);
        tft.drawFastHLine(card.x - 1, card.y - 1, card.w + 1, STACK_EDGE);
        tft.drawFastHLine(card.x - 1, card.y + card.h, card.w + 1, STACK_EDGE);
      }
    } else {
      tft.fillScreen(faceBg(style));
    }
  }
  switch (style) {
    case CLOCK_MONOLITH:   monolith(s, c, an); break;
    case CLOCK_STACKED:    stacked(s, c, an); break;
    case CLOCK_NIGHTSTAND: nightstand(s, c, an); break;
    default: break;
  }
  islandDirty = true;
  needAll = false;
  lastMinute = c.m;
  lastSecond = c.s;
  if (minute && enter >= 1) lastDim = k;
}

// ------------------------------------------------------------- Island
// With the Even Frame on, a black capsule docks on the card's right edge, the
// way a phone's island grows out of its camera. Idle it is a small dot when
// something is going on (an alarm set, music, a timer). On Stacked and Dial
// music and the timer grow it into a capsule that covers the details column
// (which comes back when it shrinks); Monolith and Horizon keep just the dot, and
// Nightstand nothing, to stay dark. Sage can switch it off (Screen fit).

enum IsKind { IS_NONE, IS_ALARM, IS_MUSIC, IS_TIMER };
static const int IS_DOT_W = 22, IS_DOT_H = 40, IS_BIG_W = 104, IS_BIG_H = 168;   // big: nearly the card's full height
static float isW = 0, isH = 0;               // the size drawn, easing towards the target
static int   isDrawW = -1, isDrawH = -1;     // what the panel shows now
static unsigned long isLast = 0, isLastBars = 0;
static int   isLastSec = -1;
static bool  isBlank = false;
static IsKind isKind = IS_NONE;
static bool  isBig = false;
static unsigned long isNow = 0;              // the time one paint of the island shows
static const LumoState* isState = nullptr;
static uint16_t isLastArt = 0;               // the cover the island last showed (display.cpp's artSerial)

static void islandReset() {
  isW = isH = 0;
  isDrawW = isDrawH = -1;
  isKind = IS_NONE;
  isLastSec = -1;
  isLastArt = artSerial;
  isBlank = false;
  detailsHidden = false;
}

static IsKind islandWant(const LumoState& s, ClockStyle style) {
  if (!framed() || !screenFit.island || style == CLOCK_NIGHTSTAND) return IS_NONE;
  if (s.tm_state == TOOL_RUNNING || s.tm_state == TOOL_PAUSED) return IS_TIMER;
  if (s.sp_playing && s.sp_title[0]) return IS_MUSIC;
  if (s.alarm_set) return IS_ALARM;
  return IS_NONE;
}

static int islandTimerLeft(const LumoState& s) {           // milliseconds
  if (s.tm_state == TOOL_PAUSED) return (int)s.tm_left_ms;
  int32_t left = (int32_t)(s.tm_end - isNow);
  return left < 0 ? 0 : left;
}

// The cover, n x n with rounded corners, averaged down from the 100 x 100 frame.
static void islandArt(AASurface& sf, int ox, int oy, int n, float rad) {
  const uint16_t* px = (const uint16_t*)artBuf;
  const uint8_t k = (uint8_t)(faceK * 255);
  for (int y = 0; y < n; y++) {
    if (oy + y < sf.y || oy + y >= sf.y + sf.h) continue;
    int sy0 = y * 100 / n, sy1 = max(sy0 + 1, (y + 1) * 100 / n);
    for (int x = 0; x < n; x++) {
      float dx = x < rad ? rad - x - 0.5f : (x >= n - rad ? x - (n - rad) + 0.5f : 0);
      float dy = y < rad ? rad - y - 0.5f : (y >= n - rad ? y - (n - rad) + 0.5f : 0);
      float cov = 1;
      if (dx > 0 && dy > 0) cov = constrain(rad + 0.5f - sqrtf(dx * dx + dy * dy), 0.0f, 1.0f);
      if (cov <= 0 || ox + x < sf.x || ox + x >= sf.x + sf.w) continue;
      int sx0 = x * 100 / n, sx1 = max(sx0 + 1, (x + 1) * 100 / n);
      int r = 0, g = 0, b = 0, cnt = 0;
      for (int yy = sy0; yy < sy1; yy++)
        for (int xx = sx0; xx < sx1; xx++) {
          uint16_t c = px[yy * 100 + xx];
          r += c >> 11; g += (c >> 5) & 63; b += c & 31; cnt++;
        }
      uint16_t c = (uint16_t)(((r / cnt) << 11) | ((g / cnt) << 5) | (b / cnt));
      sf.buf[(oy - sf.y + y) * sf.w + (ox - sf.x + x)] = aaMix(0x0000, c, (uint8_t)(k * cov));
    }
  }
}

// The island itself, onto whatever the surface already holds.
void faceIslandShape(AASurface& sf) {
  const int W = (int)(isW + 0.5f), H = (int)(isH + 0.5f);
  if (W <= 2 || H <= 2 || !isState) return;
  const LumoState& s = *isState;
  const IsKind kind = isKind;
  const bool big = isBig;
  FitCard card = fitCard();
  const int x1 = card.x + card.w, cy = card.y + card.h / 2;
  if (sf.x + sf.w <= x1 - W - 2) return;            // this surface stops short of it
  {
    float r = min(H / 2.0f, 18.0f);
    // On a black card (Stacked) a hairline shows the island's shape.
    if (drawnStyle(s.clock_style) == CLOCK_STACKED && framed())
      aaRoundRect(sf, x1 - W - 1, cy - H / 2.0f - 1, W + r + 1, H + 2, r + 1, STACK_EDGE);
    aaRoundRect(sf, x1 - W, cy - H / 2.0f, W + r, H, r, 0x0000);
    uint16_t white = aaRGB(238, 238, 238, faceK), muted = aaRGB(140, 144, 152, faceK);
    uint16_t amber = aaRGB(255, 159, 67, faceK), green = aaRGB(120, 200, 140, faceK);
    int x0 = x1 - W;
    if (big && W >= IS_BIG_W - 6 && H >= min(IS_BIG_H, fitCard().h - 16) - 4) {
      const int mid = x0 + W / 2, top = cy - H / 2;
      if (kind == IS_MUSIC) {
        const int n = 76, ax = mid - n / 2, ay = top + 14;
        if (artSerial) islandArt(sf, ax, ay, n, 9);
        else {
          uint8_t cr, cg, cb;
          displayArtTint(cr, cg, cb);
          aaRoundRect(sf, ax, ay, n, n, 9, aaRGB(cr, cg, cb, faceK));
        }
        char t[28];
        strlcpy(t, s.sp_title, sizeof(t));
        fitText(t, AA_BODY11, W - 16);
        aaTextCentered(sf, mid, ay + n + 18, t, AA_BODY11, white);
        if (s.sp_artist[0]) {
          char a[28];
          strlcpy(a, s.sp_artist, sizeof(a));
          fitText(a, AA_BODY11, W - 16);
          aaTextCentered(sf, mid, ay + n + 34, a, AA_BODY11, muted);
        }
        unsigned long now = isNow;
        for (int i = 0; i < 5; i++) {
          float h = s.sp_playing ? 3.0f + 9.0f * fabsf(sinf(now * 0.008f + i * 1.4f)) : 2.0f;
          aaRoundRect(sf, mid - 15 + i * 6, top + H - 14 - h, 3, h, 1.0f, green);
        }
      } else if (kind == IS_TIMER) {
        int left = islandTimerLeft(s);
        float frac = s.tm_total_ms ? constrain(left / (float)s.tm_total_ms, 0.0f, 1.0f) : 0.0f;
        const int dots = 28, ringY = top + 62;
        for (int i = 0; i < dots; i++) {
          float a = i * 6.2831853f / dots;
          aaDisc(sf, mid + sinf(a) * 36, ringY - cosf(a) * 36, 2.2f, i < (int)(frac * dots + 0.5f) ? amber : aaRGB(70, 56, 40, faceK));
        }
        char t[12];
        int secs = (left + 999) / 1000;
        if (secs >= 3600) snprintf(t, sizeof(t), "%d:%02d", secs / 3600, secs / 60 % 60);
        else snprintf(t, sizeof(t), "%02d:%02d", secs / 60, secs % 60);
        aaTextCentered(sf, mid, ringY + 6, t, AA_DISP14, white);
        char lab[25];
        strlcpy(lab, s.tm_label[0] ? s.tm_label : (s.tm_state == TOOL_PAUSED ? "Paused" : "Timer"), sizeof(lab));
        fitText(lab, AA_BODY11, W - 16);
        aaTextCentered(sf, mid, top + H - 22, lab, AA_BODY11, muted);
      }
    } else if (!big || W < 40) {
      // The dot: the colour says what it stands for.
      if (W >= 12) aaDisc(sf, x0 + 9, cy, 4, kind == IS_MUSIC ? green : amber);
    }
  }
}

static void islandPaint(const LumoState& s) {
  FitCard card = fitCard();
  const int x1 = card.x + card.w, cy = card.y + card.h / 2;
  AASurface sf;
  const int W = (int)(isW + 0.5f), H = (int)(isH + 0.5f);
  // Under the island is the Dial or Horizon itself, painted with it on top.
  const StripPaint under = curStyle == CLOCK_DIAL ? dialPaint : curStyle == CLOCK_HORIZON ? horizonPaint : nullptr;
  if (isBlank) {                                    // the column the island is about to cover
    isBlank = false;
    int left = FX(186);
    if (!under && aaBegin(sf, left, FY(26), x1 - left, FY(196) - FY(26), faceBg(curStyle))) aaEnd(sf);
  }
  int rw = max(W, isDrawW) + 2, rh = max(H, isDrawH) + 2;
  isDrawW = W; isDrawH = H;
  if (rw <= 2 || rh <= 2) return;
  if (under) {
    drawStrips(x1 - rw, cy - rh / 2, rw, rh, under, nullptr);
    return;
  }
  if (!aaBegin(sf, x1 - rw, cy - rh / 2, rw, rh, faceBg(curStyle))) { isDrawW = isDrawH = -1; return; }
  faceIslandShape(sf);
  aaEnd(sf);
}

static void islandTick(const LumoState& s) {
  const ClockStyle style = curStyle;
  unsigned long now = millis();
  isState = &s;
  isNow = now;
  if (!islandDirty && now - isLast < 33) return;
  IsKind kind = islandWant(s, style);
  bool grows = style == CLOCK_STACKED || style == CLOCK_DIAL;
  bool big = grows && (kind == IS_MUSIC || kind == IS_TIMER);
  float tw = kind == IS_NONE ? 0 : big ? IS_BIG_W : IS_DOT_W;
  // A Fit test with big top or bottom margins shortens the card: the island stays inside it.
  float th = kind == IS_NONE ? 0 : big ? min(IS_BIG_H, fitCard().h - 16) : IS_DOT_H;

  if (big && !detailsHidden) { detailsHidden = true; isBlank = true; }
  bool moving = fabsf(tw - isW) > 0.01f || fabsf(th - isH) > 0.01f;
  if (moving) {
    isW += (tw - isW) * 0.3f; isH += (th - isH) * 0.3f;
    if (fabsf(tw - isW) < 0.6f) isW = tw;
    if (fabsf(th - isH) < 0.6f) isH = th;
  }
  if (!big && detailsHidden && isW <= IS_DOT_W + 1) {          // shrunk: the column comes back
    detailsHidden = false;
    detailsDirty = true;
  }

  bool content = false;
  if (big && !moving) {
    if (kind == IS_TIMER) {
      int sec = (islandTimerLeft(s) + 999) / 1000;
      if (sec != isLastSec) { isLastSec = sec; content = true; }
    } else if (kind == IS_MUSIC && (now - isLastBars >= 100 || isLastArt != artSerial)) {
      isLastBars = now; isLastArt = artSerial; content = true;
    }
  }
  int W = (int)(isW + 0.5f), H = (int)(isH + 0.5f);
  if (!islandDirty && !content && !isBlank && W == isDrawW && H == isDrawH) { isLast = now; return; }
  isLast = now;
  islandDirty = false;
  isKind = kind; isBig = big;
  islandPaint(s);
}

void faceTick(const LumoState& s, const ClockNow& c) {
  const ClockStyle want = s.sunrise ? CLOCK_HORIZON : drawnStyle(s.clock_style);
  if (want != curStyle) { curStyle = want; faceReset(); }   // a sunrise starting or ending
  isState = &s;
  isNow = millis();
  faceTickInner(s, c);
  islandTick(s);
}

// ------------------------------------------------------------- Stopwatch, world
// Firmware 2.7. Sage keeps the stopwatch (desk/tools.py) and says where it
// stands; the screen counts between its messages. Both are drawn on the card
// at its true width: the words are worked out first, one painter draws them,
// and only the part that changed is painted again. The timer is in screens.cpp.

static bool toolAll = true;
static int  toolMinuteShown = -1;

void toolScreenReset() {
  toolAll = true;
  toolMinuteShown = -1;
  timerReset();
}

// "4:59", or past an hour "1:02" with the seconds apart (":34"); the
// stopwatch adds tenths (".7") under an hour.
static void splitTime(uint32_t ms, bool tenths, char* big, size_t bn, char* small, size_t sn) {
  unsigned long secs = ms / 1000;
  unsigned long h = secs / 3600, m = (secs / 60) % 60, sec = secs % 60;
  if (h) {
    snprintf(big, bn, "%lu:%02lu", h, m);
    snprintf(small, sn, ":%02lu", sec);
  } else {
    snprintf(big, bn, "%lu:%02lu", m, sec);
    if (tenths) snprintf(small, sn, ".%lu", (unsigned long)(ms / 100) % 10);
    else small[0] = '\0';
  }
}

// The card's 292 x 200 layout, centred on whatever card Screen fit leaves.
static void toolOrigin(int& ox, int& oy) {
  const FitCard c = screenCard();
  ox = c.x + (c.w - 292) / 2;
  oy = c.y + (c.h - 200) / 2;
}

// The whole screen on a reset: the frame round the card, then the card.
static void toolPaintAll(StripPaint paint) {
  const FitCard c = screenCard();
  tft.fillRect(0, 0, 320, c.y, 0x0000);
  tft.fillRect(0, c.y + c.h, 320, 240 - c.y - c.h, 0x0000);
  tft.fillRect(0, c.y, c.x, c.h, 0x0000);
  tft.fillRect(c.x + c.w, c.y, 320 - c.x - c.w, c.h, 0x0000);
  drawStrips(c.x, c.y, c.w, c.h, paint, nullptr);
}

struct StopwatchView {
  char big[12], small[8], laps[3][2][20], hint[32];
  bool dim;                                    // paused
};
static StopwatchView sw;

static void stopwatchPaint(AASurface& sf, const void*) {
  int ox, oy;
  toolOrigin(ox, oy);
  drawCard(sf);
  const uint16_t ink = aaRGB(245, 243, 238), mute = aaRGB(146, 150, 160), teal = aaRGB(70, 220, 190);
  aaText(sf, ox + 16, oy + 32, "Stopwatch", AA_DISP20, ink);
  // The big digits are centred with a fixed space for the small part, so the
  // tenths can change without moving anything.
  if (stripTouches(sf, oy + 46, 66)) {
    int wb = aaTextWidth(AA_TIME76, sw.big), ws = aaTextWidth(AA_DISP20, sw.small[0] == ':' ? ":00" : ".0") + 4;
    int x = aaText(sf, ox + 146 - (wb + ws) / 2, oy + 106, sw.big, AA_TIME76, sw.dim ? mute : ink);
    aaText(sf, x + 4, oy + 106, sw.small, AA_DISP20, mute);
  }
  for (int i = 0; i < 3; i++) {
    aaText(sf, ox + 62, oy + 132 + i * 18, sw.laps[i][0], AA_BODY13, i ? mute : teal);
    aaTextRight(sf, ox + 230, oy + 132 + i * 18, sw.laps[i][1], AA_BODY13, i ? mute : teal);
  }
  aaTextCentered(sf, ox + 146, oy + 190, sw.hint, AA_BODY13, mute);
}

static void stopwatchScreen(const LumoState& s) {
  uint32_t ms = s.sw_base_ms + (s.sw_running ? millis() - s.sw_mark : 0);
  StopwatchView v;
  memset(&v, 0, sizeof(v));
  splitTime(ms, true, v.big, sizeof(v.big), v.small, sizeof(v.small));
  v.dim = !s.sw_running && ms;
  // The last laps, newest first, numbered as Sage counts them.
  for (int i = 0; i < min((int)s.sw_lap_shown, 3); i++) {
    char big[12], small[8];
    snprintf(v.laps[i][0], sizeof(v.laps[i][0]), "Lap %u", (unsigned)(s.sw_lap_count - i));
    splitTime(s.sw_laps[s.sw_lap_shown - 1 - i], true, big, sizeof(big), small, sizeof(small));
    snprintf(v.laps[i][1], sizeof(v.laps[i][1]), "%s%s", big, small);
  }
  strlcpy(v.hint, s.sw_running ? "OK pause    > lap" : ms ? "OK carry on    < reset" : "OK start", sizeof(v.hint));

  StopwatchView old = sw;
  sw = v;
  int ox, oy;
  toolOrigin(ox, oy);
  if (toolAll) { toolPaintAll(stopwatchPaint); return; }
  if (strcmp(v.big, old.big) || v.dim != old.dim || (v.small[0] == ':') != (old.small[0] == ':')) {
    drawStrips(ox + 16, oy + 46, 260, 66, stopwatchPaint, nullptr);
  } else if (strcmp(v.small, old.small)) {     // only the tenths: just their corner
    int wb = aaTextWidth(AA_TIME76, v.big), ws = aaTextWidth(AA_DISP20, v.small[0] == ':' ? ":00" : ".0") + 4;
    drawStrips(ox + 146 - (wb + ws) / 2 + wb + 2, oy + 84, ws + 6, 28, stopwatchPaint, nullptr);
  }
  if (memcmp(v.laps, old.laps, sizeof(v.laps))) drawStrips(ox + 56, oy + 118, 180, 54, stopwatchPaint, nullptr);
  if (strcmp(v.hint, old.hint)) drawStrips(ox + 16, oy + 176, 260, 20, stopwatchPaint, nullptr);
}

struct WorldRow { char name[16], sub[32], time[12]; };
static WorldRow world[MAX_WORLD_CLOCKS + 1];
static int      worldRows = 0;                 // 0: no places yet

static void worldPaint(AASurface& sf, const void*) {
  int ox, oy;
  toolOrigin(ox, oy);
  drawCard(sf);
  const uint16_t ink = aaRGB(245, 243, 238), mute = aaRGB(146, 150, 160), line = aaRGB(56, 60, 70);
  aaText(sf, ox + 16, oy + 32, "World", AA_DISP20, ink);
  if (!worldRows) {
    aaTextCentered(sf, ox + 146, oy + 108, "Add places on the LUMO page in Sage", AA_BODY13, mute);
    return;
  }
  const int rowH = min(52, 154 / worldRows);
  for (int r = 0; r < worldRows; r++) {
    int top = oy + 42 + r * rowH, mid = top + rowH / 2;
    if (!stripTouches(sf, top, rowH)) continue;
    if (r) aaRoundRect(sf, ox + 16, top, 260, 1, 0, line);
    aaText(sf, ox + 16, mid - 1, world[r].name, AA_BODY13, r ? ink : mute);
    aaText(sf, ox + 16, mid + 14, world[r].sub, AA_BODY11, mute);
    aaTextRight(sf, ox + 276, mid + 8, world[r].time, AA_DISP20, r ? ink : mute);
  }
}

static void worldScreen(const LumoState& s, const ClockNow& c) {
  if (!toolAll && c.m == toolMinuteShown) return;
  toolMinuteShown = c.m;
  memset(world, 0, sizeof(world));
  worldRows = s.wc_count ? s.wc_count + 1 : 0;
  int here = c.h * 60 + c.m;
  for (int r = 0; r < worldRows; r++) {
    WorldRow& w = world[r];
    int mins = here + (r ? s.wc_offset[r - 1] : 0);
    int dayShift = mins < 0 ? -1 : mins >= 1440 ? 1 : 0;
    mins = (mins % 1440 + 1440) % 1440;
    char hs[4];
    hourText(s, mins / 60, hs, sizeof(hs));
    if (s.hour24) snprintf(w.time, sizeof(w.time), "%s:%02d", hs, mins % 60);
    else snprintf(w.time, sizeof(w.time), "%s:%02d %s", hs, mins % 60, mins >= 720 ? "PM" : "AM");
    strlcpy(w.name, r ? s.wc_name[r - 1] : "Here", sizeof(w.name));
    if (r == 0) {
      snprintf(w.sub, sizeof(w.sub), "%s", s.weekday);
    } else {
      int off = s.wc_offset[r - 1], a = abs(off);
      const char* day = dayShift < 0 ? "Yesterday" : dayShift > 0 ? "Tomorrow" : "Today";
      if (!off) snprintf(w.sub, sizeof(w.sub), "%s, same time", day);
      else if (a % 60) snprintf(w.sub, sizeof(w.sub), "%s, %d:%02d %s", day, a / 60, a % 60, off > 0 ? "ahead" : "behind");
      else snprintf(w.sub, sizeof(w.sub), "%s, %d h %s", day, a / 60, off > 0 ? "ahead" : "behind");
    }
  }
  toolPaintAll(worldPaint);                    // once a minute: every time on it changes
}

void toolScreenTick(ScreenMode screen, const LumoState& s) {
  static uint32_t nextDraw = 0;
  if (!framePace(nextDraw, millis(), 40, toolAll)) return;   // ~25 fps is plenty
  if (screen == SCREEN_TIMER) timerTick(s);
  else if (screen == SCREEN_STOPWATCH) stopwatchScreen(s);
  else if (screen == SCREEN_WORLD) {
    ClockNow c = clockNow();
    if (!c.synced) { c.h = s.h; c.m = s.m; }
    worldScreen(s, c);
  }
  toolAll = false;
}

// ------------------------------------------------------------- Cards
// A phone notification: who (with a disc in the app's colour holding their
// initial), the app, then the message wrapped over a few lines. An incoming
// call: the disc in the middle with rings going out, the name under it, and
// Decline / Answer in red and green. Sage's own (a reminder, the welcome) take
// Sage's orange. Each part is drawn in its own small band, so the shared
// buffer stays small.

static const uint16_t CARD_BG_PLAIN = 0x18C3;   // (24,24,28) with the frame off
static int cardRingFrame = -1;

struct CardBox { int x, y, w, h; };
static CardBox cardBox() {
  if (framed()) { FitCard c = fitCard(); return { c.x, c.y, c.w, c.h }; }
  int x = screenFit.l;
  return { x, VIS_T, 320 - screenFit.r - x, VIS_H };
}
static uint16_t cardBgColor() { return framed() ? aaRGB(28, 30, 36) : CARD_BG_PLAIN; }

static bool lightColor(uint8_t r, uint8_t g, uint8_t b) {
  return 0.299f * r + 0.587f * g + 0.114f * b > 150;
}

// The first letter or digit of the sender, upper case; "?" when there is none.
static void initialOf(const char* name, char* out) {
  out[0] = '?'; out[1] = '\0';
  for (const char* p = name; *p; p++) {
    if (isalnum((unsigned char)*p)) { out[0] = toupper(*p); return; }
  }
}

// Wraps `text` into at most maxLines lines of maxW pixels; when it doesn't all
// fit, the last line ends in "...". Returns the number of lines.
static int wrapLines(const char* text, const AAFont& f, int maxW, char lines[][64], int maxLines) {
  int n = 0;
  const char* p = text;
  char tmp[64];
  while (*p && n < maxLines) {
    while (*p == ' ') p++;
    if (!*p) break;
    int best = 0;
    const char* q = p;
    while (true) {                       // add a word at a time while it fits
      while (*q == ' ') q++;
      const char* e = q;
      while (*e && *e != ' ') e++;
      int take = min((int)(e - p), 63);
      memcpy(tmp, p, take); tmp[take] = '\0';
      if (aaTextWidth(f, tmp) > maxW) break;
      best = take;
      if (!*e || take == 63) break;
      q = e;
    }
    if (best == 0) {                     // one long word: cut it by letters
      best = 1;
      while (best < 63 && p[best]) {
        memcpy(tmp, p, best + 1); tmp[best + 1] = '\0';
        if (aaTextWidth(f, tmp) > maxW) break;
        best++;
      }
    }
    memcpy(lines[n], p, best); lines[n][best] = '\0';
    n++;
    p += best;
  }
  while (*p == ' ') p++;
  if (*p && n > 0) {                     // more than fits: end on "..."
    char* last = lines[n - 1];
    while (true) {
      snprintf(tmp, sizeof(tmp), "%s...", last);
      if (aaTextWidth(f, tmp) <= maxW || !last[0]) break;
      last[strlen(last) - 1] = '\0';
    }
    size_t len = strlen(last);
    while (len && last[len - 1] == ' ') last[--len] = '\0';
    strlcat(last, "...", 64);
  }
  return n;
}

static void cardText(int x0, int x1, int baseline, const char* txt, const AAFont& f, uint16_t color, uint16_t bg, bool centered) {
  AASurface sf;
  if (!band(sf, x0, x1, baseline, f, bg)) return;
  if (centered) aaTextCentered(sf, (x0 + x1) / 2, baseline, txt, f, color);
  else aaText(sf, x0, baseline, txt, f, color);
  aaEnd(sf);
}

// The sender's disc: the app's colour with their initial on it. A call's has
// rings going out from it (phase 0..1).
static void cardDisc(const LumoState& s, int cx, int cy, int r, bool rings, float phase) {
  uint16_t bg = cardBgColor();
  int half = rings ? r + 22 : r + 2;
  AASurface sf;
  if (!aaBegin(sf, cx - half, cy - half, 2 * half, 2 * half, bg)) return;
  uint16_t col = aaRGB(s.notif_r, s.notif_g, s.notif_b);
  if (rings) {
    for (int i = 0; i < 2; i++) {
      float u = fmodf(phase + i * 0.5f, 1.0f);
      float rr = r + 3 + u * 17;
      uint8_t fade = (uint8_t)(255 * (1 - u) * 0.55f);
      aaRing(sf, cx, cy, rr, 2.0f, aaMix(bg, col, fade));
    }
  }
  aaDisc(sf, cx, cy, r, col);
  char ini[2];
  initialOf(s.notif_title, ini);
  uint16_t ink = lightColor(s.notif_r, s.notif_g, s.notif_b) ? aaRGB(18, 18, 22) : aaRGB(250, 250, 250);
  const AAFont& f = r >= 24 ? AA_DISP20 : AA_DISP14;
  aaTextCentered(sf, cx, cy + f.ascent / 2, ini, f, ink);
  aaEnd(sf);
}

// LEFT, OK and RIGHT along the bottom: OK filled in the card's colour; a call's
// Decline and Answer filled red and green; the rest outlined.
static void cardButtons(const LumoState& s, const CardBox& b) {
  const char* labels[3] = { s.act_left, s.act_ok, s.act_right };
  if (!labels[0][0] && !labels[1][0] && !labels[2][0]) return;
  uint16_t bg = cardBgColor();
  const int pad = 12, gap = 8, h = 28;
  int w = (b.w - 2 * pad - 2 * gap) / 3;
  int y = b.y + b.h - h - 12;
  AASurface sf;
  if (!aaBegin(sf, b.x, y - 1, b.w, h + 2, bg)) return;
  for (int i = 0; i < 3; i++) {
    if (!labels[i][0]) continue;
    int x = b.x + pad + i * (w + gap);
    bool call = s.notif_kind == CARD_CALL && i != 1;
    bool filled = i == 1 || call;
    uint8_t r = s.notif_r, g = s.notif_g, bl = s.notif_b;
    if (call && i == 0) { r = 255; g = 69;  bl = 58; }
    if (call && i == 2) { r = 52;  g = 199; bl = 89; }
    if (filled) {
      aaRoundRect(sf, x, y, w, h, 8, aaRGB(r, g, bl));
    } else {
      aaRoundRect(sf, x, y, w, h, 8, aaRGB(92, 96, 108));
      aaRoundRect(sf, x + 1.5f, y + 1.5f, w - 3, h - 3, 6.5f, bg);
    }
    char text[20];
    if (i == 0) snprintf(text, sizeof(text), "< %s", labels[i]);
    else if (i == 1) snprintf(text, sizeof(text), "OK  %s", labels[i]);
    else snprintf(text, sizeof(text), "%s >", labels[i]);
    uint16_t ink = filled ? (lightColor(r, g, bl) ? aaRGB(18, 18, 22) : aaRGB(250, 250, 250)) : aaRGB(235, 236, 240);
    aaTextCentered(sf, x + w / 2, y + 18, text, AA_SEMI11, ink);
  }
  aaEnd(sf);
}

static void callCard(const LumoState& s, const CardBox& b) {
  uint16_t bg = cardBgColor();
  int cx = b.x + b.w / 2;
  cardDisc(s, cx, b.y + 58, 26, true, 0);
  cardText(b.x + 12, b.x + b.w - 12, b.y + 126, s.notif_title, AA_DISP20, aaRGB(245, 243, 238), bg, true);
  char sub[64];
  snprintf(sub, sizeof(sub), "%s  -  %s", s.notif_body[0] ? s.notif_body : "Calling", s.notif_app);
  fitText(sub, AA_BODY11, b.w - 24);
  cardText(b.x + 12, b.x + b.w - 12, b.y + 144, sub, AA_BODY11, aaRGB(140, 145, 155), bg, true);
  cardRingFrame = -1;
}

static void noteCard(const LumoState& s, const CardBox& b) {
  uint16_t bg = cardBgColor();
  const int left = b.x + 16, right = b.x + b.w - 14;
  cardDisc(s, left + 16, b.y + 30, 16, false, 0);
  char title[32];
  strlcpy(title, s.notif_title, sizeof(title));
  fitText(title, AA_DISP20, right - (left + 42));
  cardText(left + 42, right, b.y + 31, title, AA_DISP20, aaRGB(245, 243, 238), bg, false);
  char app[24];
  strlcpy(app, s.notif_app, sizeof(app));
  cardText(left + 42, right, b.y + 48, app, AA_SEMI11, aaRGB(s.notif_r, s.notif_g, s.notif_b), bg, false);
  // The message, as many lines as there is room for above the buttons.
  bool buttons = s.act_left[0] || s.act_ok[0] || s.act_right[0];
  int bottom = b.y + b.h - (buttons ? 48 : 10);
  int first = b.y + 78, step = 20;
  int room = (bottom - first) / step + 1;
  if (room > 5) room = 5;
  char lines[5][64];
  int n = room > 0 ? wrapLines(s.notif_body, AA_DISP14, right - left, lines, room) : 0;
  for (int i = 0; i < n; i++)
    cardText(left, right, first + i * step, lines[i], AA_DISP14, aaRGB(214, 218, 226), bg, false);
}

void cardDraw(const LumoState& s) {
  CardBox b = cardBox();
  uint16_t bg = cardBgColor();
  if (framed()) {
    tft.fillScreen(0x0000);
    tft.fillRect(b.x, b.y, b.w, b.h, bg);
  } else {
    tft.fillScreen(bg);
  }
  if (s.notif_kind == CARD_CALL) callCard(s, b);
  else noteCard(s, b);
  cardButtons(s, b);
}

void cardTick(const LumoState& s) {
  if (s.notif_kind != CARD_CALL) return;
  static unsigned long last = 0;
  if (millis() - last < 50) return;      // the rings, at 20 fps
  last = millis();
  CardBox b = cardBox();
  float phase = fmodf(millis() / 1600.0f, 1.0f);
  int frame = (int)(phase * 32);
  if (frame == cardRingFrame) return;
  cardRingFrame = frame;
  cardDisc(s, b.x + b.w / 2, b.y + 58, 26, true, phase);
}
