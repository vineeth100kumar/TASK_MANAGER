#pragma once
#include <Arduino.h>
#include "aa_text.h"
#include "display.h"

// Shapes and gradients for the 2.25 screens, on top of aa_text.h, and the
// strip painter they all use: a big picture is drawn DRAW_STRIP rows at a
// time into the small shared buffer and pushed as it goes, so no screen needs
// one large block of memory and nothing flashes black first.
#define DRAW_STRIP 20

// Calls paint(sf, ctx) for each strip of the rectangle, pushing each one.
// paint draws the WHOLE picture in screen coordinates; what falls outside the
// strip is cut, so skip costly parts that can't touch sf.y .. sf.y + sf.h.
typedef void (*StripPaint)(AASurface& sf, const void* ctx);
bool drawStrips(int x, int y, int w, int h, StripPaint paint, const void* ctx);   // false: no memory, nothing drawn

// Whether a surface reaches any of the rows y .. y + h.
static inline bool stripTouches(const AASurface& sf, int y, int h) { return sf.y < y + h && y < sf.y + sf.h; }

struct Rgb8 { uint8_t r, g, b; };
static inline Rgb8 rgbMix(Rgb8 a, Rgb8 b, int t) {   // t 0..256 towards b
  return { (uint8_t)(a.r + (((b.r - a.r) * t) >> 8)), (uint8_t)(a.g + (((b.g - a.g) * t) >> 8)), (uint8_t)(a.b + (((b.b - a.b) * t) >> 8)) };
}
static inline uint16_t rgb565(Rgb8 c) { return aaRGB(c.r, c.g, c.b); }
// One pixel's colour with ordered dither, so gradients don't band at 16 bits.
uint16_t ditherRGB(Rgb8 c, int x, int y);

// A top-to-bottom gradient over y0 .. y0 + h, filling the surface's part of the rectangle.
void drawGradient(AASurface& sf, int x, int y0, int w, int h, Rgb8 top, Rgb8 bottom);
// The card every 2.25 screen sits on (dark slate, a little lighter at the
// top): inside the Even Frame, or the whole case window without one. Its size
// changes with Screen fit; 292 x 200 in the usual one. Place things from it.
FitCard screenCard();
void drawCard(AASurface& sf);
extern const Rgb8 CARD_TOP, CARD_BOTTOM;

// An arc with round ends, clockwise from t0 to t1 in turns (0 is 12 o'clock).
void drawArc(AASurface& sf, float cx, float cy, float r, float width, float t0, float t1, uint16_t color);
// A convex polygon with smooth edges (up to 8 corners), at alpha 0..255.
void drawPoly(AASurface& sf, const float (*p)[2], int n, uint16_t color, uint8_t alpha = 255);
// `text` cut to fit maxW pixels, with "..." when it was cut.
void drawFit(char* text, size_t size, const AAFont& f, int maxW);
