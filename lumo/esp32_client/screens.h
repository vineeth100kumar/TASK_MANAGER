#pragma once
#include <Arduino.h>
#include "config.h"

// The screens that aren't a clock face (2.25), drawn smooth with aa_text and
// draw.h at the card's true width: nothing is squeezed. Each has a draw call
// (`full` starts it over: a new screen, or one uncovered again) and, where
// something moves, a tick for every loop.
void tasksDraw(const LumoState& s, bool full);
void tasksTick(const LumoState& s);                        // the tick drawing itself after TASK_DONE
void systemDraw(const LumoState& s, bool full);
void alarmDraw(const LumoState& s, bool full);
void alarmTick(const LumoState& s);
void timerReset();                                         // the timer and focus screen: redraw everything next tick
void timerTick(const LumoState& s);
// SCREEN_MISSED, SCREEN_RAIN and SCREEN_VOICE.
void infoDraw(ScreenMode screen, const LumoState& s, bool full);
void infoTick(ScreenMode screen, const LumoState& s);

// The music screen (Now Playing).
void nowPlayingReset();                                    // start over (fade in) next tick
void nowPlayingTick(const LumoState& s);                   // every loop on that screen; ~30 fps
