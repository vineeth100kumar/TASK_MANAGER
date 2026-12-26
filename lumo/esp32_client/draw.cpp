#include <Arduino.h>
#include <math.h>
#include "draw.h"

const Rgb8 CARD_TOP = { 38, 41, 49 }, CARD_BOTTOM = { 19, 20, 25 };

static const uint8_t BAYER[4][4] = { { 0, 8, 2, 10 }, { 12, 4, 14, 6 }, { 3, 11, 1, 9 }, { 15, 7, 13, 5 } };

bool drawStrips(int x, int y, int w, int h, StripPaint paint, const void* ctx) {
  for (int top = y; top < y + h; top += DRAW_STRIP) {
    AASurface sf;
    if (!aaBegin(sf, x, top, w, min(DRAW_STRIP, y + h - top), 0)) return false;
    paint(sf, ctx);
    aaEnd(sf);
  }
  return true;
}

uint16_t ditherRGB(Rgb8 c, int x, int y) {
  int d = BAYER[y & 3][x & 3];                 // 0..15, a fraction of one 16-bit step
  int r = min(31, (c.r * 16 + d * 8) >> 7), g = min(63, (c.g * 16 + d * 4) >> 6), b = min(31, (c.b * 16 + d * 8) >> 7);
  return (uint16_t)((r << 11) | (g << 5) | b);
}

void drawGradient(AASurface& sf, int x, int y0, int w, int h, Rgb8 top, Rgb8 bottom) {
  if (!sf.buf || h <= 0) return;
  int xa = max(x, (int)sf.x), xb = min(x + w, sf.x + sf.w);
  for (int y = max(y0, (int)sf.y); y < min(y0 + h, sf.y + sf.h); y++) {
    Rgb8 c = rgbMix(top, bottom, (y - y0) * 256 / h);
    uint16_t four[4];
    for (int i = 0; i < 4; i++) four[i] = ditherRGB(c, i, y);
    uint16_t* row = &sf.buf[(y - sf.y) * sf.w - sf.x];
    for (int px = xa; px < xb; px++) row[px] = four[px & 3];
  }
}

FitCard screenCard() {
  if (screenFit.frame) return fitCard();
  return { screenFit.l, VIS_T, 320 - screenFit.l - screenFit.r, VIS_H };
}

void drawCard(AASurface& sf) {
  FitCard c = screenCard();
  drawGradient(sf, c.x, c.y, c.w, c.h, CARD_TOP, CARD_BOTTOM);
}

static inline void blend(AASurface& sf, int x, int y, uint16_t color, float cov, uint8_t alpha) {
  if (cov <= 0) return;
  uint16_t* p = &sf.buf[(y - sf.y) * sf.w + (x - sf.x)];
  *p = aaMix(*p, color, cov >= 1 ? alpha : (uint8_t)(cov * alpha));
}

void drawArc(AASurface& sf, float cx, float cy, float r, float width, float t0, float t1, uint16_t color) {
  if (!sf.buf || t1 <= t0) return;
  if (t1 - t0 >= 1) { aaRing(sf, cx, cy, r, width, color); return; }
  const float A = 2 * (float)M_PI, hw = width / 2 + 0.5f, ro = r + hw, ri = max(0.0f, r - hw);
  const float ax = sinf(t0 * A), ay = -cosf(t0 * A), bx = sinf(t1 * A), by = -cosf(t1 * A);
  const bool wide = t1 - t0 > 0.5f;
  int x0 = max((int)floorf(cx - ro), (int)sf.x), x1 = min((int)ceilf(cx + ro), sf.x + sf.w - 1);
  int y0 = max((int)floorf(cy - ro), (int)sf.y), y1 = min((int)ceilf(cy + ro), sf.y + sf.h - 1);
  for (int y = y0; y <= y1; y++) {
    float dy = y + 0.5f - cy;
    for (int x = x0; x <= x1; x++) {
      float dx = x + 0.5f - cx, d2 = dx * dx + dy * dy;
      if (d2 > ro * ro || d2 < ri * ri) continue;
      // Clockwise of the start and anticlockwise of the end: inside the sweep.
      bool past = ax * dy - ay * dx >= 0, before = bx * dy - by * dx <= 0;
      float cov;
      if (wide ? past || before : past && before) {
        cov = hw - fabsf(sqrtf(d2) - r);
      } else {
        float ex = dx - ax * r, ey = dy - ay * r, fx = dx - bx * r, fy = dy - by * r;
        cov = hw - sqrtf(min(ex * ex + ey * ey, fx * fx + fy * fy));
      }
      blend(sf, x, y, color, cov, 255);
    }
  }
}

void drawPoly(AASurface& sf, const float (*p)[2], int n, uint16_t color, uint8_t alpha) {
  if (!sf.buf || n < 3 || n > 8) return;
  float minx = p[0][0], maxx = minx, miny = p[0][1], maxy = miny, area = 0;
  float ex[8], ey[8], ec[8];                   // each edge's inward distance, as x * ex + y * ey + ec
  for (int i = 0; i < n; i++) {
    const float* a = p[i]; const float* b = p[(i + 1) % n];
    minx = fminf(minx, a[0]); maxx = fmaxf(maxx, a[0]);
    miny = fminf(miny, a[1]); maxy = fmaxf(maxy, a[1]);
    area += a[0] * b[1] - b[0] * a[1];
  }
  int m = 0;
  for (int i = 0; i < n; i++) {
    const float* a = p[i]; const float* b = p[(i + 1) % n];
    float dx = b[0] - a[0], dy = b[1] - a[1], len = sqrtf(dx * dx + dy * dy);
    if (len < 0.001f) continue;
    float k = (area > 0 ? 1 : -1) / len;
    ex[m] = -dy * k; ey[m] = dx * k; ec[m] = (dy * a[0] - dx * a[1]) * k + 0.5f; m++;
  }
  int x0 = max((int)floorf(minx - 1), (int)sf.x), x1 = min((int)ceilf(maxx + 1), sf.x + sf.w - 1);
  int y0 = max((int)floorf(miny - 1), (int)sf.y), y1 = min((int)ceilf(maxy + 1), sf.y + sf.h - 1);
  for (int y = y0; y <= y1; y++) {
    for (int x = x0; x <= x1; x++) {
      float cov = 1;
      for (int i = 0; i < m && cov > 0; i++) cov = fminf(cov, (x + 0.5f) * ex[i] + (y + 0.5f) * ey[i] + ec[i]);
      blend(sf, x, y, color, cov, alpha);
    }
  }
}

void drawFit(char* text, size_t size, const AAFont& f, int maxW) {
  if (aaTextWidth(f, text) <= maxW) return;
  size_t n = strlen(text);
  int dots = aaTextWidth(f, "...");
  while (n > 0) {
    text[--n] = '\0';
    while (n > 0 && text[n - 1] == ' ') text[--n] = '\0';
    if (aaTextWidth(f, text) + dots <= maxW) break;
  }
  if (n + 4 <= size) strcat(text, "...");
}
