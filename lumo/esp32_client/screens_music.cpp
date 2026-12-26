#include <Arduino.h>
#include <math.h>
#include "screens.h"
#include "display.h"
#include "draw.h"
#include "aa_text.h"
#include "aa_fonts.h"
#include "anim.h"

// The music screen (the rest of the 2.25 screens are in screens.cpp).
FitCard screenBox();
void screenMargins();
static void paintCard(StripPaint paint, const void* ctx) {
  FitCard c = screenCard();
  drawStrips(c.x, c.y, c.w, c.h, paint, ctx);
}

// =====================================================================
//  Now Playing
//
//  The phone's music on the clock. Everything that moves is a function of
//  time:
//  - the screen fades in, the cover sliding a little way in from the left;
//  - a new cover wipes in from the top over the old one;
//  - a new title rises in as the old one lifts away, and a title too long
//    for its column scrolls slowly (pausing at the start);
//  - the play button morphs between play and pause;
//  - a row of level bars dances in the cover's colour while music plays
//    and lies down to a slow ripple when it's paused.
//  The phone sends no audio, so the bars are made up: layered waves with a
//  beat on the low bars, through a fast-attack, slow-release spring, which
//  reads like a real spectrum. Sage looks the song up (SONG_INFO), so the
//  beat runs at the song's tempo and the bars at its energy, the label
//  names its genre, and a line at the bottom shows the lyrics as they're
//  sung (LYRIC), or a few facts about the song in turn. A line along the
//  foot of the card shows how far the song is, when the phone says.
// =====================================================================

static const int NP_ART = 100, NP_ART_AT = 16, NP_COL = 130, NP_BARS = 24;

static unsigned long npEnterMs = 0, npArtMs = 0, npTitleMs = 0, npPlayMs = 0;
static bool  npNeedAll = true, npEntered = false, npArtWiping = false, npTitleMoving = false, npPlayMoving = false;
static bool  npPlaying = false;
static char  npTitle[64] = "", npArtist[64] = "", npOldTitle[64] = "", npOldArtist[64] = "";
static float npBar[NP_BARS];
static unsigned long npLastBars = 0, npLastText = 0;
static char  npLabelShown[40] = "";
// The line at the bottom: a lyric, or a fact about the song.
static char  npLine[100] = "", npOldLine[100] = "";
static bool  npLineLyric = false, npOldLyric = false, npLineMoving = false;
static unsigned long npLineMs = 0, npLastLine = 0, npFactMs = 0;
static uint8_t npFact = 0;

void nowPlayingReset() {
  npNeedAll = true;
  npEnterMs = millis();
  npEntered = false;
  npArtWiping = npTitleMoving = npPlayMoving = false;
  npOldTitle[0] = npOldArtist[0] = '\0';
  npLine[0] = npOldLine[0] = npLabelShown[0] = '\0';
  npLineMoving = false;
  for (int i = 0; i < NP_BARS; i++) npBar[i] = 0;
}

// The song's beat: a soft pulse at the song's tempo (118 bpm when Sage
// hasn't said).
static float npBeat(const LumoState& s, float t) {
  float f = (s.sp_bpm ? s.sp_bpm : 118) / 60.0f;
  return powf(0.5f + 0.5f * cosf(t * 6.2831853f * f), 6.0f);
}

static Rgb8 npTint() {
  Rgb8 c;
  displayArtTint(c.r, c.g, c.b);
  return c;
}

// The card, warm with the cover's colour at the top.
static const Rgb8 NP_FOOT = { 14, 13, 24 };
static Rgb8 npTop() { return rgbMix({ 24, 20, 34 }, npTint(), 70); }
static void npBack(AASurface& sf) {
  FitCard c = screenCard();
  drawGradient(sf, c.x, c.y, c.w, c.h, npTop(), NP_FOOT);
}
// A colour faded in by k from the card behind it at row y.
static uint16_t npFade(Rgb8 c, float k, int y) {
  FitCard card = screenCard();
  return rgb565(rgbMix(rgbMix(npTop(), NP_FOOT, (y - card.y) * 256 / card.h), c, (int)(256 * animClamp(k))));
}
static void npBackPaint(AASurface& sf, const void*) { npBack(sf); }

// A band to draw into, with the card behind it.
static bool npBegin(AASurface& sf, int x, int y, int w, int h) {
  if (!aaBegin(sf, x, y, w, h, 0)) return false;
  npBack(sf);
  return true;
}

// The cover, faded by k, with rows below `reveal` (0..1 of its height) left
// as they are on the panel: a new cover wipes down over the old one with a
// soft edge. `slide` moves it left of its place while the screen comes in.
static void npCover(float k, float reveal, int slide) {
  FitCard b = screenBox();
  int x = b.x + NP_ART_AT - slide, y0 = b.y + NP_ART_AT;
  const int edge = 10;
  int rows = reveal >= 1 ? NP_ART : min(NP_ART, (int)(reveal * (NP_ART + edge)));
  const uint16_t* px = (const uint16_t*)artBuf;
  uint8_t kk = (uint8_t)(animClamp(k) * 255);
  const float r = 8;
  for (int top = 0; top < rows; top += DRAW_STRIP) {
    AASurface sf;
    if (!npBegin(sf, b.x, y0 + top, NP_ART_AT + NP_ART, min(DRAW_STRIP, rows - top))) return;
    for (int y = top; y < top + sf.h; y++) {
      int a = kk, fromEdge = rows - 1 - y;
      if (reveal < 1 && fromEdge < edge) a = a * (fromEdge + 1) / (edge + 1);
      uint16_t* out = &sf.buf[(y - top) * sf.w + (x - b.x)];
      float qy = y < r ? r - y - 0.5f : y >= NP_ART - r ? y - (NP_ART - r) + 0.5f : 0;
      for (int i = 0; i < NP_ART; i++) {
        int aa = a;
        if (qy > 0) {                                // rounded corners
          float qx = i < r ? r - i - 0.5f : i >= NP_ART - r ? i - (NP_ART - r) + 0.5f : 0;
          if (qx > 0) {
            float cov = r + 0.5f - sqrtf(qx * qx + qy * qy);
            if (cov <= 0) continue;
            if (cov < 1) aa = (int)(aa * cov);
          }
        }
        out[i] = aaMix(out[i], px[y * NP_ART + i], aa);
      }
    }
    aaEnd(sf);
  }
}

// Previous, play/pause, next under the cover and the bars. `m` morphs the
// middle icon, 0 = pause bars, 1 = play triangle.
static void npControls(float k, float m) {
  FitCard b = screenBox();
  AASurface sf;
  int cy = b.y + 143, cx = b.x + b.w / 2;
  if (!npBegin(sf, cx - 60, cy - 18, 120, 37)) return;
  uint16_t ink = npFade({ 236, 234, 228 }, k, cy), mute = npFade({ 178, 168, 194 }, k, cy);
  uint16_t dark = npFade({ 24, 20, 34 }, k, cy);
  aaDisc(sf, cx, cy, 16, ink);
  // pause: two bars; play: the same two shapes become the halves of a triangle
  float e = easeInOutCubic(m);
  auto L = [e](float a, float z) { return a + (z - a) * e; };
  const float s = 6.5f;
  float left[4][2] = { { L(cx - 5.5f, cx - 4.5f), L(cy - s, cy - s - 1) }, { L(cx - 1.5f, cx + 1.25f), L(cy - s, cy - 3.6f) },
                       { L(cx - 1.5f, cx + 1.25f), L(cy + s, cy + 3.6f) }, { L(cx - 5.5f, cx - 4.5f), L(cy + s, cy + s + 1) } };
  float right[4][2] = { { L(cx + 1.5f, cx + 1.0f), L(cy - s, cy - 3.9f) }, { L(cx + 5.5f, cx + 7.5f), L(cy - s, cy) },
                        { L(cx + 5.5f, cx + 7.5f), L(cy + s, cy) }, { L(cx + 1.5f, cx + 1.0f), L(cy + s, cy + 3.9f) } };
  drawPoly(sf, left, 4, dark);
  drawPoly(sf, right, 4, dark);
  // previous and next: two small triangles each, pointing outwards
  for (int dir = -1; dir <= 1; dir += 2) {
    float bx = cx + dir * 44;
    for (int j = 0; j < 2; j++) {
      float x0 = bx + dir * (j * 7.0f - 7.0f), x1 = x0 + dir * 7.0f;
      float tri[3][2] = { { x0, cy - 5.5f }, { x0, cy + 5.5f }, { x1, (float)cy } };
      drawPoly(sf, tri, 3, mute);
    }
  }
  aaEnd(sf);
}

static int npColW() { return screenBox().w - NP_COL - 14; }

// Title and artist, mid-change if `tr` < 1, the title scrolling if it is too
// long for the column.
static void npText(float k, float tr, unsigned long now) {
  FitCard b = screenBox();
  AASurface sf;
  const int colX = b.x + NP_COL, colW = npColW(), base = b.y + 58;
  // The title has a band of its own, so a title rising in stays inside it.
  int top = base - AA_DISP20.ascent - 2, bottom = base + AA_DISP20.descent + 2;
  auto title = [&](const char* t, int dy, float kk) {
    int w = aaTextWidth(AA_DISP20, t), off = 0;
    if (k * kk < 0.04f) return;
    uint16_t ink = npFade({ 244, 242, 236 }, k * kk, base);
    if (w > colW) {                       // scroll: wait 1.8 s, glide, loop with a gap
      const int gap = 40;
      float cycle = (w + gap) / 26.0f + 1.8f;
      float u = fmodf((now - npTitleMs) / 1000.0f, cycle) - 1.8f;
      off = u > 0 ? (int)(u * 26.0f) : 0;
      aaText(sf, colX - off + w + gap, base + dy, t, AA_DISP20, ink);
    }
    aaText(sf, colX - off, base + dy, t, AA_DISP20, ink);
  };
  auto artist = [&](const char* a, float kk) {
    char buf[64];
    strlcpy(buf, a, sizeof(buf));
    drawFit(buf, sizeof(buf), AA_BODY13, colW);
    if (k * kk >= 0.04f) aaText(sf, colX, b.y + 77, buf, AA_BODY13, npFade({ 200, 190, 212 }, k * kk, b.y + 72));
  };
  bool moving = tr < 1 && npOldTitle[0];
  if (npBegin(sf, colX, top, colW, bottom - top)) {
    if (!moving) {
      title(npTitle[0] ? npTitle : "Nothing playing", 0, 1);
    } else {
      float e = easeInOutCubic(tr);
      int travel = bottom - top, lift = (int)(e * travel);
      title(npOldTitle, -lift, 1 - e);
      title(npTitle, travel - lift, e);
    }
    aaEnd(sf);
  }
  if (npBegin(sf, colX, bottom, colW, b.y + 82 - bottom)) {
    const char* idle = "Play something";
    if (!moving) artist(npArtist[0] ? npArtist : npTitle[0] ? "" : idle, 1);
    else artist(tr < 0.5f ? npOldArtist : npArtist, tr < 0.5f ? 1 - tr * 2 : tr * 2 - 1);
    aaEnd(sf);
  }
}

// The small label over the title: the genre and tempo once Sage knows them.
static void npLabelText(const LumoState& s, char* out, size_t n) {
  if (!npPlaying) { strlcpy(out, "PAUSED", n); return; }
  if (!s.sp_genre[0]) { strlcpy(out, "NOW PLAYING", n); return; }
  char raw[40];
  if (s.sp_bpm) snprintf(raw, sizeof(raw), "%s  %u BPM", s.sp_genre, s.sp_bpm);
  else snprintf(raw, sizeof(raw), "%s", s.sp_genre);
  size_t j = 0;                                   // the caps font: A-Z, 0-9 and spaces
  for (size_t i = 0; raw[i] && j + 1 < n; i++) {
    char c = toupper((unsigned char)raw[i]);
    out[j++] = (isalnum((unsigned char)c) ? c : ' ');
  }
  out[j] = '\0';
  while (j > 1 && aaTextWidth(AA_CAPS9, out, 2) > npColW()) out[--j] = '\0';
}

static void npLabel(float k, const char* text) {
  FitCard b = screenBox();
  AASurface sf;
  if (!npBegin(sf, b.x + NP_COL, b.y + 19, npColW(), 15)) return;
  Rgb8 c = rgbMix(npTint(), { 255, 255, 255 }, 70);
  aaText(sf, b.x + NP_COL, b.y + 31, text, AA_CAPS9, npFade(c, k, b.y + 28), 2);
  aaEnd(sf);
}

// The line at the bottom. Lyrics are bright, the size stepping down for a
// long line; facts are quieter. A line too long for the screen glides along
// after a moment. A new line rises in as the old one lifts away, like lyrics
// in a music app.
static int npLineW() { return screenBox().w - 24; }

static const AAFont& npLineFont(const char* t, bool lyric) {
  if (lyric && aaTextWidth(AA_DISP17, t) <= npLineW()) return AA_DISP17;
  if (lyric && aaTextWidth(AA_DISP14, t) <= npLineW()) return AA_DISP14;
  return lyric ? AA_SEMI11 : AA_BODY11;
}

static void npLineDraw(AASurface& sf, const char* t, bool lyric, int dy, float k, unsigned long since) {
  if (!t[0] || k < 0.04f) return;
  FitCard b = screenBox();
  const AAFont& f = npLineFont(t, lyric);
  const int w = aaTextWidth(f, t), colW = npLineW();
  int x = b.x + 12 + (colW - w) / 2;
  if (w > colW) {                                 // wait, then glide to the end and stay
    float u = since / 1000.0f - 1.2f;
    int off = u > 0 ? (int)fminf(u * (lyric ? 40.0f : 26.0f), (float)(w - colW)) : 0;
    x = b.x + 12 - off;
  }
  Rgb8 c = lyric ? Rgb8{ 244, 242, 236 } : rgbMix({ 178, 168, 194 }, npTint(), 90);
  aaText(sf, x, b.y + 184 + dy, t, f, npFade(c, k, b.y + 178));
}

static void npLineTick(const LumoState& s, float k, bool all, unsigned long now) {
  // What the line should say now.
  const char* want = "";
  bool lyric = false;
  if (s.sp_lyrics && s.sp_lyric[0]) {
    want = s.sp_lyric; lyric = true;
  } else if (s.sp_fact_count) {
    if (npFact >= s.sp_fact_count) npFact = 0;
    const char* f = s.sp_facts[npFact];
    int over = aaTextWidth(AA_BODY11, f) - npLineW();
    float hold = 9.0f + (over > 0 ? over / 26.0f : 0);
    if (!npLineLyric && !strcmp(npLine, f) && now - npFactMs > hold * 1000) {
      npFact = (npFact + 1) % s.sp_fact_count;
      f = s.sp_facts[npFact];
    }
    want = f;
  }
  if (strcmp(want, npLine) || lyric != npLineLyric) {
    strlcpy(npOldLine, npLine, sizeof(npOldLine));
    npOldLyric = npLineLyric;
    strlcpy(npLine, want, sizeof(npLine));
    npLineLyric = lyric;
    npLineMs = npFactMs = now;
    npLineMoving = !all;
  }

  float tr = npLineMoving ? animProgress(npLineMs, now, 420) : 1.0f;
  bool scrolling = aaTextWidth(npLineFont(npLine, npLineLyric), npLine) > npLineW() && now - npLineMs < 30000;
  if (!(all || npLineMoving || (scrolling && now - npLastLine >= 40))) return;
  npLastLine = now;

  FitCard b = screenBox();
  AASurface sf;
  if (!npBegin(sf, b.x + 12, b.y + 164, npLineW(), 26)) return;
  if (tr >= 1) {
    npLineDraw(sf, npLine, npLineLyric, 0, k, now - npLineMs);
    npLineMoving = false;
  } else {
    float e = easeInOutCubic(tr);
    const int travel = 16;
    npLineDraw(sf, npOldLine, npOldLyric, -(int)(e * travel), (1 - e) * k, 0);
    npLineDraw(sf, npLine, npLineLyric, (int)((1 - e) * travel), e * k, 0);
  }
  aaEnd(sf);
}

static void npBars(const LumoState& s, float k, float t, float dt) {
  FitCard b = screenBox();
  AASurface sf;
  const int x0 = b.x + NP_COL, top = b.y + 90, base = b.y + 116;
  const float pitch = npColW() / (float)NP_BARS, bw = pitch * 0.58f, maxH = base - top;
  if (!npBegin(sf, x0 - 1, top - 1, npColW() + 2, base - top + 2)) return;
  Rgb8 tint = npTint();
  Rgb8 from = rgbMix(tint, { 255, 255, 255 }, 40), to = rgbMix(tint, { 190, 140, 255 }, 160);
  float beat = npBeat(s, t);
  float drive = 0.75f + 0.5f * s.sp_energy;          // a calm song moves less
  for (int i = 0; i < NP_BARS; i++) {
    float u = (float)i / (NP_BARS - 1);
    float target;
    if (npPlaying) {
      float body = 0.38f + 0.22f * sinf(t * (2.3f + u * 3.1f) + i * 0.71f)
                         + 0.16f * sinf(t * (5.7f - u * 2.0f) + i * 1.93f)
                         + 0.10f * sinf(t * 11.0f + i * 2.71f);
      float tilt = 1.0f - 0.45f * u;                // more energy in the lows
      target = animClamp((body * tilt + beat * (1 - u) * 0.45f) * drive);
    } else {
      target = 0.05f + 0.05f * (0.5f + 0.5f * sinf(t * 1.4f - u * 6.0f));   // a slow ripple
    }
    float rate = target > npBar[i] ? 0.045f : 0.22f;   // fast up, slow down
    npBar[i] += (target - npBar[i]) * (1 - expf(-dt / rate));
    float h = fmaxf(3.0f, npBar[i] * maxH);
    Rgb8 c = rgbMix(from, to, i * 256 / NP_BARS);
    aaRoundRect(sf, x0 + i * pitch + (pitch - bw) / 2, base - h, bw, h, bw / 2, npFade(c, k, base - 8));
  }
  aaEnd(sf);
}

// How far the song is, along the foot of the card. Drawn when a pixel is gained.
static void npProgress(const LumoState& s, float k, bool all) {
  static int shown = -1;
  const FitCard c = screenCard();
  int w = -1;
  if (s.sp_duration_ms) {
    uint32_t at = s.sp_progress_ms + (s.sp_playing ? millis() - s.sp_at : 0);
    w = (int)((uint64_t)min(at, s.sp_duration_ms) * c.w / s.sp_duration_ms);
  }
  if (!all && w == shown) return;
  shown = w;
  AASurface sf;
  if (!aaBegin(sf, c.x, c.y + c.h - 3, c.w, 3, 0)) return;
  npBack(sf);
  if (w >= 0) {
    Rgb8 ink = rgbMix(npTint(), { 245, 243, 238 }, 110);
    uint16_t on = npFade(ink, k, sf.y), off = npFade(rgbMix(NP_FOOT, ink, 50), k, sf.y);
    for (int i = 0; i < sf.w * sf.h; i++) sf.buf[i] = i % sf.w < w ? on : off;
  }
  aaEnd(sf);
}

void nowPlayingTick(const LumoState& s) {
  static unsigned long lastDraw = 0;
  static uint32_t nextDraw = 0;
  unsigned long now = millis();
  if (!framePace(nextDraw, now, FRAME_CALM_MS, npNeedAll)) return;
  float dt = (now - lastDraw) / 1000.0f;
  if (dt > 0.2f || dt <= 0) dt = 0.033f;
  lastDraw = now;
  float t = now / 1000.0f;

  bool all = npNeedAll, back = npNeedAll;
  // What changed since the last frame starts its animation.
  if (strcmp(s.sp_title, npTitle) || strcmp(s.sp_artist, npArtist)) {
    if (!npNeedAll && npTitle[0]) {
      strlcpy(npOldTitle, npTitle, sizeof(npOldTitle));
      strlcpy(npOldArtist, npArtist, sizeof(npOldArtist));
      npTitleMoving = true;
    }
    strlcpy(npTitle, s.sp_title, sizeof(npTitle));
    strlcpy(npArtist, s.sp_artist, sizeof(npArtist));
    npTitleMs = now;
  }
  if (s.sp_playing != npPlaying) {
    npPlaying = s.sp_playing;
    if (!npNeedAll) { npPlayMoving = true; npPlayMs = now; }
    all = true;                                  // the label changes too
  }
  bool newArt = newArtReady;
  if (newArtReady) {
    newArtReady = false;
    if (!npNeedAll) { npArtWiping = true; npArtMs = now; all = true; }   // new tint for the page
  }

  float enter = npEntered ? 1.0f : animProgress(npEnterMs, now, 500);
  if (enter >= 1 && !npEntered) { npEntered = true; all = true; }
  float k = easeOutCubic(enter);
  if (enter < 1) all = true;

  if (back) {
    screenMargins();
    paintCard(npBackPaint, nullptr);
  } else if (newArt) {          // the page takes the new cover's tint; the old cover stays to be wiped over
    FitCard c = screenCard(), b = screenBox();
    int ax = b.x + NP_ART_AT, ay = b.y + NP_ART_AT;
    drawStrips(c.x, c.y, c.w, ay - c.y, npBackPaint, nullptr);
    drawStrips(c.x, ay + NP_ART, c.w, c.y + c.h - ay - NP_ART, npBackPaint, nullptr);
    drawStrips(c.x, ay, ax - c.x, NP_ART, npBackPaint, nullptr);
    drawStrips(ax + NP_ART, ay, c.x + c.w - ax - NP_ART, NP_ART, npBackPaint, nullptr);
  }

  // the cover (only where it changes: coming in, wiping, or a full redraw)
  if (all || npArtWiping) {
    float reveal = 1;
    if (npArtWiping) {
      reveal = easeInOutCubic(animProgress(npArtMs, now, 520));
      if (reveal >= 1) npArtWiping = false;
    }
    npCover(k, reveal, (int)((1 - k) * 16));
  }

  // the title and artist (redrawn while changing or scrolling)
  float tr = npTitleMoving ? animProgress(npTitleMs, now, 460) : 1.0f;
  bool scrolling = aaTextWidth(AA_DISP20, npTitle) > npColW();
  if (all || npTitleMoving || (scrolling && now - npLastText >= 40)) {
    npText(k, tr, now);
    npLastText = now;
    if (tr >= 1) npTitleMoving = false;
  }

  char label[40];
  npLabelText(s, label, sizeof(label));
  if (all || strcmp(label, npLabelShown)) {
    npLabel(k, label);
    strlcpy(npLabelShown, label, sizeof(npLabelShown));
  }

  npLineTick(s, k, all, now);

  float pm = npPlayMoving ? animProgress(npPlayMs, now, 240) : 1.0f;
  if (all || npPlayMoving) {
    npControls(k, npPlaying ? 1 - pm : pm);    // shows pause while playing
    if (pm >= 1) npPlayMoving = false;
  }

  float bdt = npLastBars ? (now - npLastBars) / 1000.0f : dt;
  if (bdt > 0.2f) bdt = 0.2f;
  npLastBars = now;
  npBars(s, k, t, bdt);
  npProgress(s, k, all);
  npNeedAll = false;
}
