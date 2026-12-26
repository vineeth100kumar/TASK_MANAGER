#include <Arduino.h>
#include <math.h>
#include "faces.h"
#include "display.h"
#include "draw.h"
#include "aa_fonts.h"
#include "anim.h"

// Horizon (2.25): the sky at this time of day, the sun or the moon crossing it,
// two hills, the time, and one line under it. The whole picture is painted
// again only when something in it changes: once a minute, and about every
// 10 s through a sunrise.

void faceIslandShape(AASurface& sf);             // faces.cpp: the island, on top

static const int SUN_UP = 375, SUN_DOWN = 1110;  // 6:15 and 18:30, when Sage hasn't said
static const int HILL_TOP = 120;                 // hills never rise above this row of the card

struct Sky { Rgb8 top, mid, low, hill, front; };
static const Sky SKY_DAWN  = { { 38, 54, 110 }, { 184, 100, 122 }, { 255, 190, 130 }, { 92, 60, 92 }, { 44, 34, 62 } };
static const Sky SKY_DAY   = { { 28, 80, 158 }, { 72, 132, 198 }, { 196, 220, 232 }, { 58, 110, 128 }, { 26, 62, 82 } };
static const Sky SKY_NIGHT = { { 7, 9, 26 }, { 18, 24, 58 }, { 44, 46, 92 }, { 20, 24, 50 }, { 8, 10, 24 } };

// Everything the picture is made of; a change in any of it paints it again.
struct HzScene {
  Sky     sky;
  int16_t sunX, sunY;                            // the sun's (or moon's) centre
  uint8_t moon, stars, glow, bright;             // stars, glow and brightness 0..255
  char    time[8], line[40];
};
static HzScene  hz;
static bool     hzAll = true;
static int      hzOX, hzOY, hzGlowFor = -1;      // the card's 292 x 200 corner; what the glow table holds
static uint8_t  hzHill[2][320];                  // each column's hill top, quarter rows below HILL_TOP
static uint8_t  hzGlow[513];                     // glow by distance squared / radius squared

static Sky skyMix(const Sky& a, const Sky& b, int t) {
  return { rgbMix(a.top, b.top, t), rgbMix(a.mid, b.mid, t), rgbMix(a.low, b.low, t), rgbMix(a.hill, b.hill, t), rgbMix(a.front, b.front, t) };
}

// Night, dawn, day, dusk, night, blended by the minute around sunrise and sunset.
static Sky skyAt(int m, int up, int down, int& night) {
  const int at[6] = { up - 60, up, up + 75, down - 75, down, down + 60 };
  const Sky* sky[6] = { &SKY_NIGHT, &SKY_DAWN, &SKY_DAY, &SKY_DAY, &SKY_DAWN, &SKY_NIGHT };
  int i = 0;
  while (i < 6 && m >= at[i]) i++;
  if (i == 0 || i == 6) { night = 256; return SKY_NIGHT; }
  int t = (m - at[i - 1]) * 256 / max(1, at[i] - at[i - 1]);
  night = sky[i - 1] == &SKY_NIGHT ? 256 - t : sky[i] == &SKY_NIGHT ? t : 0;
  return skyMix(*sky[i - 1], *sky[i], t);
}

float sunriseK(const LumoState& s) {
  if (!s.sunrise || !s.sunrise_total_ms) return 0;
  int32_t left = (int32_t)(s.sunrise_end - millis());
  return constrain(1.0f - left / (float)s.sunrise_total_ms, 0.0f, 1.0f);
}

static void hzScene(const LumoState& s, const ClockNow& c, HzScene& v) {
  memset(&v, 0, sizeof(v));
  const int m = c.h * 60 + c.m;
  const int up = s.sun_up >= 0 ? s.sun_up : SUN_UP, down = s.sun_down >= 0 ? s.sun_down : SUN_DOWN;
  float bright = 0.5f + 0.5f * clockPhase(c.minuteOfDay).level;
  bool night;
  if (s.sunrise) {
    // Deep night to sunrise, in steps of about 10 s, the sun coming up.
    uint32_t step = (s.sunrise_total_ms - (uint32_t)max((int32_t)0, (int32_t)(s.sunrise_end - millis()))) / 10000;
    float k = constrain(step * 10000.0f / max((uint32_t)1, s.sunrise_total_ms), 0.0f, 1.0f);
    int t = (int)(k * 256);
    v.sky = skyMix(SKY_NIGHT, SKY_DAWN, t);
    v.sunX = hzOX + 226;
    v.sunY = hzOY + 178 - (int)(54 * k);
    v.stars = 255 - min(255, t);
    v.glow = min(255, t);
    bright = 0.5f + 0.5f * k;
    night = true;
  } else {
    int stars;
    v.sky = skyAt(m, up, down, stars);
    night = m < up || m >= down;
    v.moon = night;
    // Across the right side of the sky (the time has the left).
    float u = night ? ((m - down + 1440) % 1440) / (float)max(1, 1440 - down + up)
                    : (m - up) / (float)max(1, down - up);
    u = animClamp(u);
    v.sunX = hzOX + 208 + (int)(48 * u);    // clear of the island's dot
    v.sunY = hzOY + (night ? 96 - (int)(52 * sinf(u * 3.14159265f)) : 132 - (int)(90 * sinf(u * 3.14159265f)));
    v.stars = min(255, stars);
    v.glow = 255;
    bright = 1 - (1 - bright) * stars / 256;       // dimmed only as far as the sky is dark
  }
  v.bright = (uint8_t)(bright * 32) * 255 / 32;

  if (s.hour24) snprintf(v.time, sizeof(v.time), "%02d:%02d", c.h, c.m);
  else snprintf(v.time, sizeof(v.time), "%d:%02d", c.h % 12 == 0 ? 12 : c.h % 12, c.m);

  char what[24];
  const char* d = s.date;
  while (*d == '0') d++;
  if (s.alarm_set && night) {
    snprintf(what, sizeof(what), "Alarm %d:%02d", s.hour24 ? s.alarm_h : s.alarm_h % 12 ? s.alarm_h % 12 : 12, s.alarm_m);
  } else {
    snprintf(what, sizeof(what), "%s %s", s.weekday, d);
  }
  if (s.temp_c != 0.0f || s.wx_day || s.sun_up >= 0) snprintf(v.line, sizeof(v.line), "%s   %.0f\x7F", what, s.temp_c);
  else strlcpy(v.line, what, sizeof(v.line));    // no weather yet
}

void horizonPaint(AASurface& sf, const void*) {
  const FitCard c = screenCard();
  const int left = screenFit.frame ? c.x : 0, right = screenFit.frame ? c.x + c.w : 320;
  const float k = hz.bright / 255.0f;
  const int x0 = max(left, (int)sf.x), x1 = min(right, sf.x + sf.w);

  // The sky, row by row, with the glow round the sun or moon.
  const Rgb8 halo = hz.moon ? Rgb8{ 190, 200, 255 } : Rgb8{ 255, 236, 190 };
  const int R = hz.moon ? 48 : 90, R2 = R * R;
  for (int y = max(c.y, (int)sf.y); y < min(c.y + c.h, sf.y + sf.h); y++) {
    int v = constrain((y - hzOY) * 256 / 150, 0, 256);
    Rgb8 row = v < 141 ? rgbMix(hz.sky.top, hz.sky.mid, v * 256 / 141) : rgbMix(hz.sky.mid, hz.sky.low, (v - 141) * 256 / 115);
    uint16_t four[4];
    for (int i = 0; i < 4; i++) four[i] = ditherRGB(row, i, y);
    uint16_t* p = &sf.buf[(y - sf.y) * sf.w - sf.x];
    int dy = y - hz.sunY;
    for (int x = x0; x < x1; x++) {
      int dx = x - hz.sunX, d2 = dx * dx + dy * dy;
      int g = d2 < R2 ? hzGlow[d2 * 512 / R2] * hz.glow / 255 : 0;
      p[x] = g ? ditherRGB(rgbMix(row, halo, g), x, y) : four[x & 3];
    }
  }

  // Stars, steady.
  if (hz.stars)
    for (int i = 0; i < 46; i++) {
      int x = hzOX + (i * 97 + 13) % 292 - sf.x, y = hzOY + (i * 53 + 7) % 112 - sf.y;
      if ((unsigned)x >= (unsigned)sf.w || (unsigned)y >= (unsigned)sf.h) continue;
      uint16_t* p = &sf.buf[y * sf.w + x];
      *p = aaMix(*p, aaRGB(220, 226, 255, k), (51 + (i * 37 % 60) * 255 / 100) * hz.stars / 255);
    }
  aaDisc(sf, hz.sunX, hz.sunY, hz.moon ? 10 : 12, hz.moon ? aaRGB(236, 240, 255, k) : aaRGB(255, 244, 214));

  // Two hills, the near one darker; a soft edge from the quarter rows.
  for (int l = 0; l < 2; l++)
    for (int x = x0; x < x1; x++) {
      int top4 = (hzOY + HILL_TOP) * 4 + hzHill[l][x];
      for (int y = max(top4 / 4, (int)sf.y); y < min(c.y + c.h, sf.y + sf.h); y++) {
        int cov = (y + 1) * 4 - top4;
        if (cov <= 0) continue;
        Rgb8 col = l ? hz.sky.front : rgbMix(hz.sky.hill, hz.sky.front, constrain((y - top4 / 4) * 256 / 60, 0, 256));
        uint16_t* p = &sf.buf[(y - sf.y) * sf.w + x - sf.x];
        *p = aaMix(*p, ditherRGB(col, x, y), cov >= 4 ? 255 : cov * 64);
      }
    }

  // The time, with a soft drop shadow so it reads over a pale sky.
  if (stripTouches(sf, hzOY + 80 - AA_TIME76.ascent - 1, AA_TIME76.ascent + 5)) {
    aaText(sf, hzOX + 17, hzOY + 82, hz.time, AA_TIME76, aaMix(rgb565(hz.sky.mid), 0, 100), -2);
    aaText(sf, hzOX + 16, hzOY + 80, hz.time, AA_TIME76, aaRGB(245, 243, 238, k), -2);
  }
  aaText(sf, hzOX + 18, hzOY + 187, hz.line, AA_BODY13, aaRGB(236, 232, 236, k));
  faceIslandShape(sf);
}

void horizonReset() { hzAll = true; }

static void hzLayout() {
  const FitCard c = screenCard();
  hzOX = c.x + (c.w - 292) / 2;
  hzOY = c.y + (c.h - 200) / 2;
  for (int x = 0; x < 320; x++) {
    float X = x - hzOX;
    float far_  = 146 - 14 * sinf(X * 0.021f + 0.6f) - 7 * sinf(X * 0.057f);
    float near_ = 166 - 10 * sinf(X * 0.016f + 2.4f) - 5 * sinf(X * 0.043f + 1);
    hzHill[0][x] = (uint8_t)((far_ - HILL_TOP) * 4 + 0.5f);
    hzHill[1][x] = (uint8_t)((near_ - HILL_TOP) * 4 + 0.5f);
  }
}

static void hzGlowTable(bool moon) {
  if (hzGlowFor == moon) return;
  hzGlowFor = moon;
  const float R = moon ? 48 : 90, scale = moon ? 16 : 30, amp = moon ? 0.35f : 0.75f, floor_ = expf(-R / scale);
  for (int i = 0; i <= 512; i++)
    hzGlow[i] = (uint8_t)(255 * amp * (expf(-sqrtf(i / 512.0f) * R / scale) - floor_));
}

void horizonTick(const LumoState& s, const ClockNow& c) {
  static uint32_t nextDraw = 0;
  if (!framePace(nextDraw, millis(), 200, hzAll)) return;
  if (hzAll) hzLayout();
  HzScene v;
  hzScene(s, c, v);
  if (!hzAll && !memcmp(&v, &hz, sizeof(v))) return;
  hz = v;
  hzGlowTable(hz.moon);

  const FitCard card = screenCard();
  if (hzAll) {                                   // the frame only: the card is painted over what was there
    tft.fillRect(0, 0, 320, card.y, 0x0000);
    tft.fillRect(0, card.y + card.h, 320, 240 - card.y - card.h, 0x0000);
    if (screenFit.frame) {
      tft.fillRect(0, card.y, card.x, card.h, 0x0000);
      tft.fillRect(card.x + card.w, card.y, 320 - card.x - card.w, card.h, 0x0000);
    }
  }
  hzAll = false;
  if (screenFit.frame) drawStrips(card.x, card.y, card.w, card.h, horizonPaint, nullptr);
  else drawStrips(0, card.y, 320, card.h, horizonPaint, nullptr);
}
