#include <Arduino.h>
#include <math.h>
#include "screens.h"
#include "display.h"
#include "draw.h"
#include "aa_text.h"
#include "aa_fonts.h"
#include "anim.h"
#include "clockkeeper.h"

// Every screen here is painted by one function that draws the whole picture in
// screen coordinates. A change redraws only its rectangle through that same
// function, so a partial redraw always matches a full one.

static const Rgb8 INK = { 245, 243, 238 }, MUTED = { 146, 150, 160 }, ORANGE = { 255, 122, 60 },
                  AMBER = { 255, 166, 72 }, VIOLET = { 166, 140, 255 }, GREEN = { 84, 214, 140 },
                  RED = { 255, 108, 92 };

// The 292 x 200 the layouts are made for, in the middle of the card (smaller
// only when the card is). screens_music.cpp uses these two as well.
FitCard screenBox() {
  FitCard c = screenCard();
  int w = min(c.w, 292), h = min(c.h, 200);
  return { c.x + (c.w - w) / 2, c.y + (c.h - h) / 2, w, h };
}

// Black round the card (the Even Frame, or the hidden edges). The card itself
// is painted straight over what was there, so nothing flashes.
void screenMargins() {
  FitCard c = screenCard();
  if (c.y > 0) tft.fillRect(0, 0, 320, c.y, 0);
  if (c.y + c.h < 240) tft.fillRect(0, c.y + c.h, 320, 240 - c.y - c.h, 0);
  if (c.x > 0) tft.fillRect(0, c.y, c.x, c.h, 0);
  if (c.x + c.w < 320) tft.fillRect(c.x + c.w, c.y, 320 - c.x - c.w, c.h, 0);
}

static void paintCard(StripPaint paint, const void* ctx) {
  FitCard c = screenCard();
  drawStrips(c.x, c.y, c.w, c.h, paint, ctx);
}

static inline float clamp01(float t) { return animClamp(t); }
static inline uint16_t col(Rgb8 c) { return rgb565(c); }

static void textFit(AASurface& sf, int x, int base, const char* txt, const AAFont& f, uint16_t color, int maxW) {
  char b[100];
  strlcpy(b, txt, sizeof(b));
  drawFit(b, sizeof(b), f, maxW);
  aaText(sf, x, base, b, f, color);
}

// Wraps `text` into at most maxLines lines of maxW pixels, ending the last in
// "..." when it doesn't all fit (then `cut` is set). Returns the lines used.
#define WRAP_LEN 120
static int wrapText(const char* text, const AAFont& f, int maxW, char lines[][WRAP_LEN], int maxLines, bool* cut = nullptr) {
  int n = 0;
  const char* p = text;
  char tmp[WRAP_LEN];
  while (n < maxLines) {
    while (*p == ' ') p++;
    if (!*p) break;
    int best = 0;
    for (const char* e = p; *e;) {                 // a word at a time while it fits
      while (*e == ' ') e++;
      while (*e && *e != ' ') e++;
      int take = min((int)(e - p), WRAP_LEN - 4);
      memcpy(tmp, p, take); tmp[take] = '\0';
      if (aaTextWidth(f, tmp) > maxW) break;
      best = take;
      if (take == WRAP_LEN - 4) break;
    }
    if (!best) {                                   // one long word: cut it by letters
      for (best = 1; best < WRAP_LEN - 4 && p[best]; best++) {
        memcpy(tmp, p, best + 1); tmp[best + 1] = '\0';
        if (aaTextWidth(f, tmp) > maxW) break;
      }
    }
    memcpy(lines[n], p, best); lines[n][best] = '\0';
    n++;
    p += best;
  }
  while (*p == ' ') p++;
  if (cut) *cut = *p;
  if (*p && n) {
    char* last = lines[n - 1];
    size_t len = strlen(last);
    while (len && aaTextWidth(f, last) + aaTextWidth(f, "...") > maxW) last[--len] = '\0';
    while (len && last[len - 1] == ' ') last[--len] = '\0';
    strlcat(last, "...", WRAP_LEN);
  }
  return n;
}

static void tickMark(AASurface& sf, float x, float y, float k, float t, uint16_t color) {   // t 0..1 of it drawn
  if (t <= 0) return;
  float a = clamp01(t / 0.4f), b = clamp01((t - 0.4f) / 0.6f);
  aaLine(sf, x - 3.5f * k, y + 0.5f * k, x - 3.5f * k + 2.5f * k * a, y + 0.5f * k + 2.5f * k * a, 2 * k, color);
  if (b > 0) aaLine(sf, x - k, y + 3 * k, x - k + 5 * k * b, y + 3 * k - 6 * k * b, 2 * k, color);
}

// ------------------------------------------------------------- Tasks
#define TICK_MS 600

struct TaskRow { char time[6]; char title[96]; bool overdue; };
static void taskParse(const char* in, TaskRow& r) {
  r.time[0] = '\0';
  if (isdigit((unsigned char)in[0]) && isdigit((unsigned char)in[1]) && in[2] == ':' &&
      isdigit((unsigned char)in[3]) && isdigit((unsigned char)in[4]) && in[5] == ' ') {
    memcpy(r.time, in, 5); r.time[5] = '\0';
    in += 6;
  }
  strlcpy(r.title, in, sizeof(r.title));
  size_t n = strlen(r.title);
  r.overdue = n >= 10 && !strcmp(r.title + n - 10, " (overdue)");
  if (r.overdue) r.title[n - 10] = '\0';
}

// How far the ticked row's animation is, 0..1.
static float tickProgress(const LumoState& s) {
  return s.task_ticked < 0 ? 1 : animProgress(s.task_ticked_at, millis(), TICK_MS);
}

static float tickP = 1;                 // the moment being painted
static bool  tasksHint(const LumoState& s) { return s.task_count && s.task_sel >= 0; }   // all three hints
static bool  tasksTimes(const LumoState& s) {
  TaskRow r;
  for (int i = 0; i < s.task_count; i++) { taskParse(s.tasks[i], r); if (r.time[0]) return true; }
  return false;
}
static FitCard taskRowRect(int i) {
  FitCard b = screenBox();
  int rowH = (b.h - 64) / 5;
  return { b.x + 10, b.y + 42 + i * rowH, b.w - 20, rowH };
}
static FitCard taskCountRect() {
  FitCard b = screenBox();
  return { b.x + b.w - 120, b.y + 10, 108, 28 };
}

static void tasksPaint(AASurface& sf, const void* ctx) {
  const LumoState& s = *(const LumoState*)ctx;
  FitCard b = screenBox();
  drawCard(sf);
  if (stripTouches(sf, b.y + 8, 30)) {
    aaText(sf, b.x + 16, b.y + 30, "Today", AA_DISP20, col(INK));
    if (s.tasks_total) {
      bool moving = s.task_ticked >= 0 && tickP < 1;
      int done = s.tasks_done;
      float shown = done;
      if (moving && done > 0) {
        shown = done - 1 + easeInOutCubic(tickP);
        if (tickP < 0.55f) done--;
      }
      float cx = b.x + b.w - 28, cy = b.y + 23;
      aaRing(sf, cx, cy, 10, 3.4f, col({ 58, 62, 72 }));
      drawArc(sf, cx, cy, 10, 3.4f, 0, min(1.0f, shown / s.tasks_total), col(GREEN));
      char t[16];
      snprintf(t, sizeof(t), "%d of %d", done, s.tasks_total);
      aaTextRight(sf, b.x + b.w - 46, b.y + 27, t, AA_BODY11, col(MUTED));
    }
  }
  if (!s.task_count) {
    float cx = b.x + b.w / 2.0f, cy = b.y + 94;
    bool done = s.tasks_total > 0;
    aaRing(sf, cx, cy, 25, 3, col(done ? GREEN : Rgb8{ 72, 77, 90 }));
    if (done) tickMark(sf, cx - 0.5f, cy, 2.6f, 1, col(GREEN));
    aaTextCentered(sf, cx, b.y + 150, done ? "All done for today" : "Nothing planned today", AA_DISP20, col(INK));
    return;
  }
  bool times = tasksTimes(s);
  for (int i = 0; i < s.task_count && i < 5; i++) {
    FitCard r = taskRowRect(i);
    if (!stripTouches(sf, r.y, r.h)) continue;
    bool sel = i == s.task_sel, ticked = i == s.task_ticked;
    float p = ticked ? tickP : 0;
    TaskRow t;
    taskParse(s.tasks[i], t);
    float mid = r.y + r.h / 2.0f, cx = b.x + 27;
    int base = r.y + r.h / 2 + 5;
    if (sel) aaRoundRect(sf, r.x, r.y + 1, r.w, r.h - 2, 8, col({ 58, 63, 76 }));
    aaRing(sf, cx, mid, 7, 1.6f, col(sel ? INK : Rgb8{ 110, 114, 125 }));
    if (p > 0) {
      aaDisc(sf, cx, mid, 8.5f * easeOutCubic(p / 0.45f), col(GREEN));
      tickMark(sf, cx, mid, 1, (p - 0.35f) / 0.35f, col({ 16, 40, 26 }));
    }
    int x = b.x + 43;
    if (times) {
      aaText(sf, x, base, t.time, AA_SEMI11, col(sel && p < 0.55f ? ORANGE : MUTED));
      x += 40;
    }
    int right = r.x + r.w - 8;
    if (t.overdue) {
      aaTextRight(sf, right, base, "overdue", AA_SEMI11, col(p < 0.55f ? RED : MUTED));
      right -= aaTextWidth(AA_SEMI11, "overdue") + 8;
    }
    drawFit(t.title, sizeof(t.title), AA_BODY13, right - x);
    aaText(sf, x, base, t.title, AA_BODY13, col(rgbMix(INK, MUTED, (int)(256 * clamp01((p - 0.45f) / 0.2f)))));
    float strike = clamp01((p - 0.55f) / 0.45f);
    if (strike > 0) aaLine(sf, x, mid + 0.5f, x + aaTextWidth(AA_BODY13, t.title) * strike, mid + 0.5f, 1.2f, col(MUTED));
  }
  if (stripTouches(sf, b.y + b.h - 22, 20)) {
    static const char* const keys[3] = { "< >", "OK", "Hold OK" };
    static const char* const what[3] = { "Choose", "Tick", "Focus" };
    static const int at[3] = { 28, 110, 178 };
    for (int i = 0; i < (tasksHint(s) ? 3 : 1); i++) {
      int x = aaText(sf, b.x + at[i], b.y + b.h - 10, keys[i], AA_SEMI11, col(ORANGE));
      aaText(sf, x + 6, b.y + b.h - 10, what[i], AA_BODY11, col(MUTED));
    }
  }
}

// What is on screen, to redraw only what changed.
static uint32_t taskShown[5];
static uint32_t taskHeadShown, taskLayoutShown;
static unsigned long tickDrawn = 0;     // the tick whose last frame is up

static uint32_t hashText(const char* t, uint32_t h = 2166136261u) {
  while (*t) h = (h ^ (uint8_t)*t++) * 16777619u;
  return h;
}

void tasksDraw(const LumoState& s, bool full) {
  uint32_t layout = s.task_count | (tasksHint(s) << 8) | (tasksTimes(s) << 9) | ((!s.task_count && s.tasks_total) << 10);
  uint32_t head = s.tasks_done | (s.tasks_total << 8) | ((s.task_ticked >= 0) << 16);
  tickP = tickProgress(s);
  if (s.task_ticked >= 0 && tickP >= 1) tickDrawn = s.task_ticked_at;
  bool all = full || layout != taskLayoutShown;
  if (full) screenMargins();
  if (all) paintCard(tasksPaint, &s);
  for (int i = 0; i < 5; i++) {
    uint32_t h = i < s.task_count ? hashText(s.tasks[i]) * 4 + (i == s.task_sel) * 2 + (i == s.task_ticked) : 0;
    if (!all && h != taskShown[i] && i < s.task_count) {
      FitCard r = taskRowRect(i);
      drawStrips(r.x, r.y, r.w, r.h, tasksPaint, &s);
    }
    taskShown[i] = h;
  }
  if (!all && head != taskHeadShown) {
    FitCard r = taskCountRect();
    drawStrips(r.x, r.y, r.w, r.h, tasksPaint, &s);
  }
  taskHeadShown = head;
  taskLayoutShown = layout;
}

void tasksTick(const LumoState& s) {
  static uint32_t nextDraw = 0;
  if (s.task_ticked < 0 || s.task_ticked >= s.task_count || tickDrawn == s.task_ticked_at) return;
  if (!framePace(nextDraw, millis(), FRAME_CALM_MS)) return;
  tickP = tickProgress(s);
  if (tickP >= 1) tickDrawn = s.task_ticked_at;
  FitCard r = taskRowRect(s.task_ticked), c = taskCountRect();
  drawStrips(r.x, r.y, r.w, r.h, tasksPaint, &s);
  drawStrips(c.x, c.y, c.w, c.h, tasksPaint, &s);
}

// ------------------------------------------------------------- Pi
struct PiShown { int v[4]; };
static PiShown pi;

static const char* piStatus(Rgb8& c) {
  c = AMBER;
  if (pi.v[0] >= 80) { c = RED; return "Hot"; }
  if (pi.v[0] >= 70) return "Warm";
  if (pi.v[1] >= 90) return "Busy";
  c = GREEN;
  return "Healthy";
}

static FitCard piGaugeRect(int i) {
  FitCard b = screenBox();
  int step = (b.w - 88) / 3;                       // 68 in the usual card
  return { b.x + 44 + i * step - 31, b.y + 74, 62, 64 };
}
static FitCard piStatusRect() {
  FitCard b = screenBox();
  return { b.x + b.w - 96, b.y + 14, 84, 22 };
}

static void piPaint(AASurface& sf, const void*) {
  FitCard b = screenBox();
  drawCard(sf);
  if (stripTouches(sf, b.y + 8, 32)) {
    aaText(sf, b.x + 16, b.y + 32, "Raspberry Pi", AA_DISP20, col(INK));
    Rgb8 c;
    const char* word = piStatus(c);
    int x = b.x + b.w - 16 - aaTextWidth(AA_BODY11, word);
    aaText(sf, x, b.y + 29, word, AA_BODY11, col(MUTED));
    aaDisc(sf, x - 9, b.y + 25, 3.5f, col(c));
  }
  static const char* const names[4] = { "Temp", "CPU", "Memory", "Disk" };
  for (int i = 0; i < 4; i++) {
    FitCard r = piGaugeRect(i);
    float cx = r.x + 31, cy = r.y + 32;
    if (stripTouches(sf, r.y, r.h)) {
      Rgb8 c = i == 0 ? (pi.v[0] >= 80 ? RED : AMBER) : i == 1 ? Rgb8{ 90, 200, 250 } : i == 2 ? VIOLET : GREEN;
      aaRing(sf, cx, cy, 26, 6, col({ 50, 54, 64 }));
      drawArc(sf, cx, cy, 26, 6, 0, min(0.9999f, pi.v[i] / 100.0f), col(c));
      char t[8];
      snprintf(t, sizeof(t), i ? "%d%%" : "%d\x7F", pi.v[i]);
      aaTextCentered(sf, cx + 1, cy + 6, t, aaTextWidth(AA_DISP17, t) > 36 ? AA_BODY13 : AA_DISP17, col(INK));
    }
    aaTextCentered(sf, cx, r.y + 82, names[i], AA_BODY11, col(MUTED));
  }
}

void systemDraw(const LumoState& s, bool full) {
  PiShown now = { { constrain((int)(s.cpu_temp + 0.5f), 0, 150), min((int)s.cpu_pct, 100),
                    min((int)s.ram_pct, 100), min((int)s.disk_pct, 100) } };
  Rgb8 c;
  const char* was = piStatus(c);
  PiShown old = pi;
  pi = now;
  if (full) { screenMargins(); paintCard(piPaint, &s); return; }
  for (int i = 0; i < 4; i++) {
    FitCard r = piGaugeRect(i);
    if (now.v[i] != old.v[i]) drawStrips(r.x, r.y, r.w, r.h, piPaint, &s);
  }
  if (strcmp(was, piStatus(c))) {
    FitCard r = piStatusRect();
    drawStrips(r.x, r.y, r.w, r.h, piPaint, &s);
  }
}

// ------------------------------------------------------------- Timer and focus
// TIME76's digits at 5/8 (or half, past an hour) of their size, so the time
// fills the arc: each pixel averages the source under it.
static int digitsWidth(const char* t, int num, int den) { return aaTextWidth(AA_TIME76, t) * num / den; }

static void scaledDigits(AASurface& sf, int x, int base, const char* t, int num, int den, uint16_t color) {
  const AAFont& f = AA_TIME76;
  int pen = 0;                                     // in source pixels
  for (; *t; t++) {
    const char* at = strchr(f.chars, *t);
    if (!at) continue;
    const AAGlyph& g = f.glyphs[at - f.chars];
    const uint8_t* bits = f.bits + g.offset;
    int sx = pen + g.left, sy = g.top;             // the glyph's corner, from the pen
    pen += g.adv;
    int x0 = sx * num / den - 1, x1 = (sx + g.w) * num / den + 1;
    int y0 = sy * num / den - 1, y1 = (sy + g.h) * num / den + 1;
    for (int dy = y0; dy <= y1; dy++) {
      int py = base + dy - sf.y;
      if ((unsigned)py >= (unsigned)sf.h) continue;
      for (int dx = x0; dx <= x1; dx++) {
        int px = x + dx - sf.x;
        if ((unsigned)px >= (unsigned)sf.w) continue;
        int sum = 0;
        for (int j = 0; j < 4; j++) {
          int vy = (dy * 8 + 2 * j + 1) * den - sy * num * 8;       // from the glyph's top, in 1/(8 num)
          int v = vy / (num * 8);
          if (vy < 0 || v >= g.h) continue;
          for (int i = 0; i < 4; i++) {
            int ux = (dx * 8 + 2 * i + 1) * den - sx * num * 8;
            int u = ux / (num * 8);
            if (ux < 0 || u >= g.w) continue;
            int k = v * g.w + u;
            sum += (k & 1) ? (bits[k >> 1] & 15) : (bits[k >> 1] >> 4);
          }
        }
        if (sum) {
          uint16_t* p = &sf.buf[py * sf.w + px];
          *p = aaMix(*p, color, (uint8_t)(sum * 255 / 240));
        }
      }
    }
  }
}

#define ARC_STEPS 464        // about one a pixel of the arc's length
struct TimerShown {
  uint8_t state, focus, brk, session, sessions;
  int arc;                   // ARC_STEPS of the ring left
  char time[12], label[25];
};
static TimerShown tm;
static bool tmAll = true;

void timerReset() { tmAll = true; }

static FitCard timerTimeRect() {
  FitCard b = screenBox();
  return { b.x + 94 - 63, b.y + 100 - 22, 126, 44 };
}

static void timerPaint(AASurface& sf, const void*) {
  FitCard b = screenBox();
  drawCard(sf);
  float cx = b.x + 94, cy = b.y + 100;
  bool done = tm.state == TOOL_DONE;
  Rgb8 c = done || tm.brk ? GREEN : tm.focus ? VIOLET : ORANGE;
  Rgb8 track = rgbMix({ 44, 47, 58 }, c, 26);
  if (tm.state == TOOL_IDLE) c = rgbMix(c, track, 170);
  drawArc(sf, cx, cy, 74, 11, 0, 0.9999f, col(track));
  if (tm.arc > 0) drawArc(sf, cx, cy, 74, 11, 0, min(0.9999f, tm.arc / (float)ARC_STEPS), col(c));
  uint16_t ink = col(tm.state == TOOL_PAUSED || tm.state == TOOL_IDLE ? MUTED : INK);
  FitCard t = timerTimeRect();
  if (stripTouches(sf, t.y, t.h)) {
    if (done && (tm.focus || tm.brk)) {
      aaTextCentered(sf, cx, cy + 8, "Done", AA_DISP20, ink);
    } else {
      int num = 5, den = 8;
      if (digitsWidth(tm.time, num, den) > 124) { num = 1; den = 2; }
      scaledDigits(sf, cx - digitsWidth(tm.time, num, den) / 2, cy + 57 * num / den / 2, tm.time, num, den, ink);
    }
  }

  int x = b.x + 188, maxW = b.w - 188 - 6;
  aaText(sf, x, b.y + 48, tm.brk ? "BREAK" : tm.focus ? "FOCUS" : "TIMER", AA_CAPS9, col(c), 2);
  int y = b.y + 72;
  if (tm.label[0]) {
    char lines[2][WRAP_LEN];
    int n = wrapText(tm.label, AA_DISP17, maxW, lines, 2);
    for (int i = 0; i < n; i++, y += 19) aaText(sf, x, y, lines[i], AA_DISP17, col(INK));
  }
  if (tm.sessions) {
    char line[24];
    snprintf(line, sizeof(line), "Session %u of %u", tm.session, tm.sessions);
    aaText(sf, x, y + 1, line, AA_BODY11, col(MUTED));
  }

  const char* hint[3][2] = { { nullptr, nullptr }, { nullptr, nullptr }, { nullptr, nullptr } };
  if (tm.state == TOOL_RUNNING || tm.state == TOOL_PAUSED) {
    hint[0][0] = "OK"; hint[0][1] = tm.state == TOOL_PAUSED ? "Resume" : "Pause";
    hint[1][0] = ">";  hint[1][1] = "+1 minute";
    hint[2][0] = "<";  hint[2][1] = "Cancel";
  } else if (tm.state == TOOL_IDLE) {
    hint[0][0] = "OK"; hint[0][1] = "Start again";
  } else if (tm.brk) {
    bool last = tm.session >= tm.sessions;
    hint[0][0] = "OK"; hint[0][1] = last ? "Finish" : "Next session";
  } else if (tm.focus) {
    hint[0][0] = "OK"; hint[0][1] = strcmp(tm.label, "Focus") ? "Tick task" : "Finish";   // "Focus": no task
    hint[1][0] = ">";  hint[1][1] = "Start break";
  } else {
    aaText(sf, x, b.y + 140, "Any button", AA_BODY11, col(MUTED));
    aaText(sf, x, b.y + 156, "to stop", AA_BODY11, col(MUTED));
  }
  for (int i = 0; i < 3; i++) {
    if (!hint[i][0]) continue;
    int hy = b.y + 136 + i * 20;
    aaText(sf, x, hy, hint[i][0], AA_SEMI11, col(c));
    aaText(sf, x + 24, hy, hint[i][1], AA_BODY11, col(MUTED));
  }
}

// The part of the ring the arc's end passed over, from step a to step b.
static void timerArcRedraw(int a, int b) {
  FitCard box = screenBox();
  float cx = box.x + 94, cy = box.y + 100;
  float x0 = 1000, y0 = 1000, x1 = -1000, y1 = -1000;
  int lo = min(a, b), hi = max(a, b);
  for (int i = lo;; i = min(hi, i + 8)) {
    float t = i * 6.2831853f / ARC_STEPS;
    float x = cx + 74 * sinf(t), y = cy - 74 * cosf(t);
    x0 = fminf(x0, x); x1 = fmaxf(x1, x); y0 = fminf(y0, y); y1 = fmaxf(y1, y);
    if (i == hi) break;
  }
  drawStrips((int)x0 - 9, (int)y0 - 9, (int)(x1 - x0) + 19, (int)(y1 - y0) + 19, timerPaint, nullptr);
}

void timerTick(const LumoState& s) {
  uint32_t left = 0;
  if (s.tm_state == TOOL_RUNNING) left = (int32_t)(s.tm_end - millis()) > 0 ? s.tm_end - millis() : 0;
  else if (s.tm_state == TOOL_PAUSED) left = s.tm_left_ms;
  else if (s.tm_state == TOOL_IDLE) left = s.tm_total_ms;

  TimerShown now;
  memset(&now, 0, sizeof(now));
  now.state = s.tm_state; now.focus = s.tm_focus; now.brk = s.tm_break;
  now.session = s.tm_session; now.sessions = s.tm_sessions;
  if (s.tm_state == TOOL_DONE) now.arc = ARC_STEPS;
  else if (s.tm_total_ms) now.arc = (int)ceilf(ARC_STEPS * min(1.0f, left / (float)s.tm_total_ms));
  // Rounded up, so "0:00" shows only when it has run out.
  unsigned long sec = (left + 999) / 1000;
  if (sec >= 3600) snprintf(now.time, sizeof(now.time), "%lu:%02lu:%02lu", sec / 3600, sec / 60 % 60, sec % 60);
  else snprintf(now.time, sizeof(now.time), "%lu:%02lu", sec / 60, sec % 60);
  strlcpy(now.label, s.tm_label, sizeof(now.label));

  bool all = tmAll || now.state != tm.state || now.focus != tm.focus || now.brk != tm.brk ||
             now.session != tm.session || now.sessions != tm.sessions || strcmp(now.label, tm.label);
  int was = tm.arc;
  bool time = strcmp(now.time, tm.time);
  tm = now;
  if (all) {
    if (tmAll) screenMargins();
    tmAll = false;
    paintCard(timerPaint, nullptr);
    return;
  }
  if (tm.arc != was) timerArcRedraw(was, tm.arc);
  if (time) {
    FitCard t = timerTimeRect();
    drawStrips(t.x, t.y, t.w, t.h, timerPaint, nullptr);
  }
}

// ------------------------------------------------------------- Missed, Rain, Voice
static void missedPaint(AASurface& sf, const void* ctx) {
  const LumoState& s = *(const LumoState*)ctx;
  FitCard b = screenBox();
  drawCard(sf);
  aaText(sf, b.x + 16, b.y + 32, "While you were out", AA_DISP20, col(INK));
  if (!s.missed_count) aaTextCentered(sf, b.x + b.w / 2, b.y + 108, "Nothing new", AA_BODY13, col(MUTED));
  for (int i = 0; i < s.missed_count && i < MAX_MISSED; i++) {
    const MissedApp& m = s.missed[i];
    int y = b.y + 46 + i * 42;
    if (!stripTouches(sf, y, 37)) continue;
    aaRoundRect(sf, b.x + 10, y, b.w - 20, 37, 10, col({ 50, 54, 65 }));
    aaDisc(sf, b.x + 27, y + 18.5f, 6, aaRGB(m.r, m.g, m.b));
    char n[4];
    snprintf(n, sizeof(n), "%u", m.n);
    aaTextRight(sf, b.x + b.w - 22, y + 24, n, AA_DISP17, col(INK));
    int maxW = b.w - 22 - aaTextWidth(AA_DISP17, n) - 10 - 44;
    textFit(sf, b.x + 44, y + 16, m.app, AA_SEMI11, col(INK), maxW);
    textFit(sf, b.x + 44, y + 30, m.text, AA_BODY11, col(MUTED), maxW);
  }
  int x = aaText(sf, b.x + 28, b.y + b.h - 13, "OK", AA_SEMI11, col(ORANGE));
  aaText(sf, x + 6, b.y + b.h - 13, s.missed_count ? "Clear all" : "Close", AA_BODY11, col(MUTED));
}

// Rain: the drops fall in the empty corner right of "RAIN SOON".
static uint32_t dropMs = 0;
static FitCard rainDropRect() {
  FitCard b = screenBox();
  return { b.x + b.w - 148, b.y + 4, 140, 28 };
}

static void rainPaint(AASurface& sf, const void* ctx) {
  const LumoState& s = *(const LumoState*)ctx;
  FitCard b = screenBox(), c = screenCard();
  drawGradient(sf, c.x, c.y, c.w, c.h, { 30, 44, 72 }, { 12, 17, 30 });
  FitCard d = rainDropRect();
  if (stripTouches(sf, d.y, d.h)) {
    for (int i = 0; i < 9; i++) {
      int x = d.x + 6 + (i * 47) % (d.w - 10);
      int fall = (int)((dropMs * (34 + (i * 13) % 20) / 1000 + i * 23) % (d.h - 9));
      int a = 256 - abs(fall - (d.h - 9) / 2) * 340 / d.h;       // fades in and out at the ends
      aaLine(sf, x, d.y + fall, x - 2, d.y + fall + 8, 1.2f, col(rgbMix({ 28, 40, 66 }, { 96, 134, 190 }, a)));
    }
  }
  aaText(sf, b.x + 18, b.y + 34, "RAIN SOON", AA_CAPS9, col({ 130, 190, 255 }), 2);
  int maxW = b.w - 36;
  textFit(sf, b.x + 18, b.y + 62, s.rain_title, aaTextWidth(AA_DISP20, s.rain_title) > maxW ? AA_DISP17 : AA_DISP20, col(INK), maxW);
  char lines[2][WRAP_LEN];
  int n = wrapText(s.rain_note, AA_BODY13, maxW, lines, 2);
  for (int i = 0; i < n; i++) aaText(sf, b.x + 18, b.y + 82 + i * 16, lines[i], AA_BODY13, col({ 190, 204, 226 }));
  int pitch = (b.w - 28) / RAIN_HOURS, x0 = b.x + (b.w - (pitch * (RAIN_HOURS - 1) + 15)) / 2;
  for (int i = 0; i < RAIN_HOURS; i++) {
    int pct = min((int)s.rain_pct[i], 100), h = 3 + pct * 55 / 100;
    aaRoundRect(sf, x0 + i * pitch, b.y + 168 - h, 15, h, min(3.0f, h / 2.0f),
                col(rgbMix({ 60, 96, 156 }, { 120, 190, 255 }, pct * 256 / 100)));
  }
  for (int i = 0; i < RAIN_HOURS; i += 3) {
    int hr = (s.rain_h0 + i) % 24;
    char t[8];
    if (s.hour24) snprintf(t, sizeof(t), "%02d:00", hr);
    else snprintf(t, sizeof(t), "%d %s", hr % 12 ? hr % 12 : 12, hr >= 12 ? "PM" : "AM");
    aaTextCentered(sf, x0 + i * pitch + 8, b.y + 186, t, AA_BODY11, col(MUTED));
  }
}

// Voice: the subtitle under a row of bars that move as if to the words.
#define SAY_BARS 25
static uint32_t sayMs = 0;
static char sayLines[3][WRAP_LEN];
static int  sayCount = 0;
static const AAFont* sayFont = &AA_DISP17;
static uint8_t sayH[SAY_BARS];

static void sayWrap(const char* text) {
  int maxW = screenBox().w - 28;
  bool cut = false;
  sayFont = &AA_DISP17;
  sayCount = wrapText(text, *sayFont, maxW, sayLines, 3, &cut);
  if (cut) {
    sayFont = &AA_DISP14;
    sayCount = wrapText(text, *sayFont, maxW, sayLines, 3);
  }
}

static void sayHeights() {
  float t = sayMs / 1000.0f;
  float level = 0.35f + 0.65f * fabsf(sinf(t * 5.1f) * 0.6f + sinf(t * 8.7f + 1) * 0.4f);
  for (int i = 0; i < SAY_BARS; i++) {
    float d = fabsf(i - 12.0f) / 12.0f;
    sayH[i] = (uint8_t)(4 + 54 * level * (1 - d * d) * (0.45f + 0.55f * fabsf(sinf(i * 1.7f + t * 9))));
  }
}

static FitCard sayBarRect(int i) {              // one bar's column: the gaps never change
  FitCard b = screenBox();
  return { b.x + b.w / 2 - 125 + i * 10, b.y + 46, 5, 60 };
}

static void sayPaint(AASurface& sf, const void*) {
  FitCard b = screenBox(), c = screenCard();
  // A soft glow behind the bars.
  int cx = b.x + b.w / 2, cy = b.y + 76;
  for (int y = max((int)sf.y, c.y); y < min(sf.y + sf.h, c.y + c.h); y++) {
    long dy2 = (long)(y - cy) * (y - cy);
    for (int x = max((int)sf.x, c.x); x < min(sf.x + sf.w, c.x + c.w); x++) {
      long d2 = (long)(x - cx) * (x - cx) * 4 / 9 + dy2;
      int k = d2 >= 16384 ? 256 : (int)(d2 >> 6);
      sf.buf[(y - sf.y) * sf.w + x - sf.x] = ditherRGB(rgbMix({ 24, 58, 84 }, { 10, 13, 20 }, k), x, y);
    }
  }
  if (stripTouches(sf, cy - 30, 60)) {
    for (int i = 0; i < SAY_BARS; i++) {
      if (cx - 125 + i * 10 >= sf.x + sf.w || cx - 120 + i * 10 <= sf.x) continue;
      aaRoundRect(sf, cx - 125 + i * 10, cy - sayH[i] / 2.0f, 5, sayH[i], 2.5f,
                  col(rgbMix({ 110, 210, 255 }, { 170, 140, 255 }, i * 256 / SAY_BARS)));
    }
  }
  for (int i = 0; i < sayCount; i++)
    aaTextCentered(sf, cx, b.y + 156 - (sayCount - 1) * 11 + i * 22, sayLines[i], *sayFont, col(INK));
}

static StripPaint infoPainter(ScreenMode screen) {
  return screen == SCREEN_MISSED ? missedPaint : screen == SCREEN_RAIN ? rainPaint : sayPaint;
}

void infoDraw(ScreenMode screen, const LumoState& s, bool full) {
  static uint32_t shown = 0;
  uint32_t h = screen;
  if (screen == SCREEN_MISSED) {
    for (int i = 0; i < s.missed_count && i < MAX_MISSED; i++)
      h = hashText(s.missed[i].app, hashText(s.missed[i].text, h * 31 + s.missed[i].n * 7 + s.missed[i].r + s.missed[i].g * 3 + s.missed[i].b * 5));
    h = h * 31 + s.missed_count;
  } else if (screen == SCREEN_RAIN) {
    h = hashText(s.rain_title, hashText(s.rain_note));
    for (int i = 0; i < RAIN_HOURS; i++) h = h * 31 + s.rain_pct[i];
    h = h * 31 + s.rain_h0 * 2 + s.hour24;
  } else {
    h = hashText(s.voice_subtitle);
  }
  if (!full && h == shown) return;
  shown = h;
  if (screen == SCREEN_RAIN) dropMs = millis();
  if (screen == SCREEN_VOICE) {
    sayWrap(s.voice_subtitle);
    sayMs = millis();
    sayHeights();
  }
  if (full) screenMargins();
  paintCard(infoPainter(screen), &s);
}

void infoTick(ScreenMode screen, const LumoState& s) {
  static uint32_t nextDraw = 0;
  if (screen != SCREEN_RAIN && screen != SCREEN_VOICE) return;
  if (!framePace(nextDraw, millis(), 50)) return;   // 20 fps
  if (screen == SCREEN_RAIN) {
    dropMs = millis();
    FitCard r = rainDropRect();
    drawStrips(r.x, r.y, r.w, r.h, rainPaint, &s);
  } else {
    sayMs = millis();
    sayHeights();
    for (int i = 0; i < SAY_BARS; i++) {
      FitCard r = sayBarRect(i);
      drawStrips(r.x, r.y, r.w, r.h, sayPaint, &s);
    }
  }
}

// ------------------------------------------------------------- Alarm
// A sun coming up behind the two buttons, the time over it. Only the Stop
// button moves (it breathes with the motor's beat).
static char alarmLabel[28], alarmTime[8], alarmAm[3], alarmSnooze[20];
static int  alarmPulse = 0;                     // 0..16

static void alarmSky(AASurface& sf) {
  FitCard b = screenBox(), c = screenCard();
  static const struct { int16_t at; Rgb8 c; } stops[] = {   // by distance, in half pixels
    { 0, { 255, 196, 110 } }, { 100, { 244, 130, 66 } }, { 190, { 196, 78, 56 } },
    { 290, { 120, 42, 60 } }, { 420, { 26, 18, 38 } }, { 32000, { 26, 18, 38 } } };
  int cx = b.x + b.w / 2, cy = b.y + b.h + 22;
  long r = 0;
  for (int y = max((int)sf.y, c.y); y < min(sf.y + sf.h, c.y + c.h); y++) {
    long dy2 = (long)(y - cy) * (y - cy);
    for (int x = max((int)sf.x, c.x); x < min(sf.x + sf.w, c.x + c.w); x++) {
      long d2 = ((long)(x - cx) * (x - cx) * 35 / 64 + dy2) * 4;   // wider than tall
      while (r * r > d2) r--;                                     // the root, a step at a time
      while ((r + 1) * (r + 1) <= d2) r++;
      int i = 0;
      while (r >= stops[i + 1].at) i++;
      Rgb8 col = i >= 4 ? stops[4].c : rgbMix(stops[i].c, stops[i + 1].c, (r - stops[i].at) * 256 / (stops[i + 1].at - stops[i].at));
      sf.buf[(y - sf.y) * sf.w + x - sf.x] = ditherRGB(col, x, y);
    }
  }
}

static FitCard alarmStopRect() {
  FitCard b = screenBox();
  return { b.x + 16, b.y + b.h - 52, b.w / 2 - 20, 36 };
}
static FitCard alarmTimeRect() {
  FitCard b = screenBox();
  return { b.x, b.y + 40, b.w, 72 };
}

static void alarmPaint(AASurface& sf, const void*) {
  FitCard b = screenBox();
  alarmSky(sf);
  int cx = b.x + b.w / 2;
  if (alarmLabel[0] && stripTouches(sf, b.y + 14, 22)) {
    char t[28];
    strlcpy(t, alarmLabel, sizeof(t));
    drawFit(t, sizeof(t), AA_DISP17, b.w - 28);
    aaTextCentered(sf, cx, b.y + 30, t, AA_DISP17, col({ 255, 226, 200 }));
  }
  FitCard t = alarmTimeRect();
  if (stripTouches(sf, t.y, t.h)) {
    int wt = aaTextWidth(AA_TIME76, alarmTime), wa = alarmAm[0] ? aaTextWidth(AA_DISP17, alarmAm) + 7 : 0;
    int x = cx - (wt + wa) / 2;
    aaText(sf, x, b.y + 105, alarmTime, AA_TIME76, col(INK));
    if (alarmAm[0]) aaText(sf, x + wt + 7, b.y + 105, alarmAm, AA_DISP17, col(INK));
  }
  FitCard p = alarmStopRect();
  if (stripTouches(sf, p.y, p.h)) {
    aaRoundRect(sf, p.x, p.y, p.w, p.h, 18, col(rgbMix({ 255, 248, 238 }, { 255, 206, 150 }, alarmPulse * 16)));
    aaTextCentered(sf, p.x + p.w / 2, p.y + 23, "OK  Stop", AA_BODY13, col({ 60, 24, 20 }));
    int x = b.x + b.w - 16 - p.w;
    aaRoundRect(sf, x, p.y, p.w, p.h, 18, col({ 92, 36, 40 }));
    aaTextCentered(sf, x + p.w / 2, p.y + 23, alarmSnooze, AA_BODY13, col({ 255, 236, 220 }));
  }
}

// The words to show; true when they changed.
static bool alarmWords(const LumoState& s) {
  ClockNow c = clockNow();
  if (!c.synced) { c.h = s.h; c.m = s.m; }
  char t[8], am[3] = "", snooze[20], label[28];
  int h = c.h;
  if (!s.hour24) { snprintf(am, sizeof(am), "%s", h >= 12 ? "PM" : "AM"); h %= 12; if (!h) h = 12; }
  snprintf(t, sizeof(t), s.hour24 ? "%02d:%02d" : "%d:%02d", h, c.m);
  snprintf(snooze, sizeof(snooze), "Snooze %u  >", s.snooze_minutes);
  strlcpy(label, s.alarm_label, sizeof(label));
  bool changed = strcmp(t, alarmTime) || strcmp(am, alarmAm) || strcmp(snooze, alarmSnooze) || strcmp(label, alarmLabel);
  strcpy(alarmTime, t); strcpy(alarmAm, am); strcpy(alarmSnooze, snooze); strcpy(alarmLabel, label);
  return changed;
}

static unsigned long alarmSince = 0;

void alarmDraw(const LumoState& s, bool full) {
  if (full) { alarmSince = millis(); alarmPulse = 0; screenMargins(); }
  alarmWords(s);
  paintCard(alarmPaint, nullptr);
}

void alarmTick(const LumoState& s) {
  static uint32_t nextDraw = 0;
  if (!framePace(nextDraw, millis(), 66)) return;   // ~15 fps
  if (alarmWords(s)) { paintCard(alarmPaint, nullptr); return; }
  // "bu-bump" every 1.3 s, like the motor and the light.
  float u = fmodf((millis() - alarmSince) / 1000.0f, 1.3f);
  auto swell = [](float x, float len) {
    if (x < 0 || x >= len) return 0.0f;
    float r = animClamp(x / 0.15f), f = 1 - x / len;
    return r * r * (3 - 2 * r) * f * f;
  };
  int pulse = (int)(animClamp(swell(u, 0.5f) + 0.7f * swell(u - 0.26f, 0.6f)) * 16 + 0.5f);
  if (pulse == alarmPulse) return;
  alarmPulse = pulse;
  FitCard p = alarmStopRect();
  drawStrips(p.x, p.y, p.w, p.h, alarmPaint, nullptr);
}
