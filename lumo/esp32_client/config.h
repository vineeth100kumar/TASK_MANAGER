#pragma once
#include <Arduino.h>

// ===================== PINS =====================
#define TFT_CS        8
#define TFT_DC        7
#define BUTTON_PIN    1
#define BUZZER_PIN    9    // Active LOW (BC557): buzzer + vibration motor in parallel, see HAPTICS
#define NEOPIXEL_PIN  10
#define NUMPIXELS     6
#define BL_PIN        20   // GPIO20 (RX pad): the LCD backlight (LED) pin, PWM-dimmed (2.23)
#define TEST_PIN      BL_PIN  // old name kept for the wiring-test commands

// ===================== BACKLIGHT =====================
// GPIO20 drives the panel's LED pin through LEDC PWM. A high carrier is silent
// and shows no flicker; a wide duty range plus a gamma curve makes the low end
// controllable. 100% holds the pin steady high, which is the brightest the
// panel can go (a pin can't drive it past its own 3.3 V). The slider never
// goes below BL_MIN_PCT, so the screen can't be dimmed to black and lost.
#define BL_FREQ       20000  // PWM carrier: 20 kHz, above hearing and flicker
#define BL_RES        12     // duty bits: 0..4095, for smooth fades
#define BL_GAMMA      2.2f   // perceptual curve: the slider feels even
#define BL_DEFAULT    100    // % at boot: full brightness
#define BL_MIN_PCT    10     // the slider's floor (0 only from the off test)
#define BL_FADE_MS    380    // a brightness change eases over this
#define BL_WAKE_MS    420    // the gentle fade-in at power-on

// ===================== WIFI + PI SERVER =====================
// The Wi-Fi name, password and the Pi's address live in secrets.h, which is
// gitignored so they never end up in the repository again. Copy
// secrets.example.h to secrets.h and fill it in before flashing by USB.
//
// LUMO keeps them in flash too (store.cpp, storeNetLoad), so a build without
// secrets.h still knows them: that's the build GitHub makes for updates over
// Wi-Fi (ota.cpp). The very first flash must be by USB with secrets.h.
#if __has_include("secrets.h")
#include "secrets.h"
#ifndef DESK_TOKEN
#error "Add DESK_TOKEN to secrets.h (see secrets.example.h): the pairing code from Sage on the Pi."
#endif
#else
#define WIFI_SSID   ""
#define WIFI_PASS   ""
#define PI_HOSTNAME ""
#define DESK_TOKEN  ""
#endif

// ===================== PI SERVER =====================
#define PI_WS_PORT   8765
#define PI_WS_PATH   "/"

// ===================== THE LINK TO THE PI =====================
// Keeping the link up: the clock pings the Pi and gives up on a link that
// stays quiet (the Pi restarted, or the Wi-Fi went), then tries again, sooner
// at first and less often the longer the Pi stays away.
#define LINK_PING_MS        10000   // a ping this often
#define LINK_DEAD_MS        35000   // nothing from the Pi for this long: the link is gone
#define LINK_HELLO_MS       10000   // the Pi must accept the pairing code within this
#define LINK_CONNECT_MS     3000    // reaching the Pi and its handshake, each give up after this
#define LINK_RETRY_MIN_MS   1000    // first retry after a drop...
#define LINK_RETRY_MAX_MS   30000   // ...doubling up to this (with a little randomness)
#define WIFI_REJOIN_MS      20000   // Wi-Fi gone this long: join the network again
#define WIFI_RESET_MS       120000  // still gone after this: restart the Wi-Fi radio
#define LINK_KICK_MS        120000  // Wi-Fi up but the Pi out of reach this long: join the network again (and every 2 min after)
#define LINK_REBOOT_MS      900000  // still out of reach after 15 min: restart LUMO, once per outage
#define LOOP_WDT_MS         30000   // loop() stuck this long: the watchdog restarts LUMO
#define LINK_BADGE_MS       30000   // the clock face shows a small dot once Sage has been away this long
#define CLOCK_NTP_AFTER_MS  600000  // no time from the Pi for 10 min: set the clock from internet time...
#define CLOCK_NTP_EVERY_MS  900000  // ...every 15 min while that lasts

// ===================== NTP / TIMEZONE =====================
#define GMT_OFFSET_SEC  (5 * 3600 + 30 * 60)
#define DAYLIGHT_OFFSET 0
#define NTP_SERVER1     "pool.ntp.org"
#define NTP_SERVER2     "time.nist.gov"

// ===================== HAPTICS =====================
// BUZZER_PIN (GPIO9) drives a BC557 through R1. The BC557 is a PNP: emitter on
// 3V3, so pin LOW = on. Its collector feeds the vibration motor directly and
// the buzzer through C1 (1 nF), both returning to GND. There is no flyback
// diode across the motor.
//
// What the hardware showed (2.7-2.8.3): fully on (DC) runs the motor but the
// buzzer is heard; short knocks at 87-90% on 50-80 kHz with 10/9-bit duty
// left the motor still. Your old clock (workinprogmess11) knocked at 220/255
// (86%) on 50 kHz, 8-bit, for 50 ms per press, and that vibrated with no
// buzz, so those are the defaults now. Strength sets how long a knock runs.
// Only the alarm uses a tone. To tune live from the serial monitor (115200):
//   hz 50000    change the carrier        duty 86   change the on-duty (%)
//   tick / knock / buzz   try an effect   haptic    show the settings
// then put the pair that feels right and stays quiet here.
// If you fit a diode (1N4148 or SS14) across the motor, set HAPTIC_MOTOR_DC
// to 0 to get smooth PWM strength instead.
#define HAPTIC_MOTOR_DC    1      // 1 = knocks at a fixed on-duty (this board); 0 = smooth PWM (needs a flyback diode)
#define HAPTIC_FREQ        50000  // knock carrier: 50 kHz, as the old clock (workinprogmess11) used
#define HAPTIC_ON_DUTY     92     // % on-time during a knock: 235/255, a bit above the old clock's 86% for a stronger kick (100 = DC: buzzer heard)
#define HAPTIC_RES         8      // duty bits: 8, as the old clock (fewer only above ~300 kHz)
#define HAPTIC_TICK_US     100    // how often a PWM envelope moves (on/off drive uses 1 ms)
#define HAPTIC_EDGE_MS     5      // shortest rise or fall in PWM mode
#define HAPTIC_FALL_MS     10     // how a knock lets go
#define HAPTIC_MIN_DUTY    60     // PWM mode: % on-time at strength 1
#define HAPTIC_MAX_DUTY    100    // PWM mode: % on-time at strength 100
#define HAPTIC_MIN_LEN_PCT 50     // on/off mode: knock length at strength 1, % of the base length
#define HAPTIC_MAX_LEN_PCT 200    // on/off mode: knock length at strength 100
#define HAPTIC_STRENGTH    100    // default strength 0-100 until Sage sends one (0 = off)
#define HAPTIC_NIGHT_PCT   60     // notifications at night run at this % (presses don't)

// Per-effect tuning. Peaks are 0-255 of the strength above; lengths in ms.
#define HFX_TICK_PEAK      235    // every button press: one crisp tick
#define HFX_TICK_HOLD_MS   40     // a press runs ~70 ms at strength 70 (the old clock ran 50 ms)
#define HFX_KICK_MS        10     // a tick opens at full power for this long to spin up
#define HFX_HOLD_PEAK      230    // OK held: a soft tick, then a firm one
#define HFX_KNOCK_PEAK     245    // a notification: two knocks
#define HFX_KNOCK_HOLD_MS  55
#define HFX_KNOCK_GAP_MS   120
#define HFX_REMIND_PEAK    255    // a reminder: two longer, firmer knocks
#define HFX_REMIND_HOLD_MS 85
#define HFX_REMIND_GAP_MS  150
#define HFX_PULSE_PEAK     200    // a soft swell (breath)
#define HFX_PULSE_MS       700
#define HFX_RAMP_PEAK      230    // ramp up / ramp down
#define HFX_RAMP_MS        450
#define HFX_BEAT_PEAK      230    // heartbeat "bu-bump"

// The alarm: the one sound LUMO makes.
#define ALARM_SILENT_MS    6000   // a gentle start: this long on the motor alone before any sound (0 = off)
#define ALARM_TONE_HZ      2700   // the buzzer's loudest pitch (Classic; the others move around it)
#define ALARM_TONE_DUTY    50     // % on-time at full volume (a square wave is loudest at 50)
#define ALARM_START_PCT    25     // first beeps at this % of full volume...
#define ALARM_BUILD_MS     20000  // ...building to full over this long (Pulse; each sound has its own, see tones.h)
#define ALARM_URGENT_MS    120000 // still ringing after this much sound: the pauses between cycles halve

// ===================== BUTTON VOLTAGE THRESHOLDS =====================
#define V_OK    0.15f
#define V_UP    0.60f
#define V_DOWN  0.22f
#define V_LEFT  3.30f
#define V_RIGHT 0.33f
#define V_TOL   0.05f

// ===================== SCREEN AREA =====================
// The part of the 320x240 panel the case window shows, as the number of
// columns / rows it hides on each side (set in Sage: LUMO > Clock > Screen
// fit, with a Fit test; these are the defaults). Every screen fits its layout
// into what is left, so nothing ends up behind the bezel. The right side can
// hide nothing: past the panel's last column the window shows bare glass.
#define SCREEN_WIN_L  6
#define SCREEN_WIN_R  0
#define SCREEN_WIN_T  0
#define SCREEN_WIN_B  4

// The Even Frame (2.15, off until switched on in Sage): the clock faces sit on a
// square-cornered card inside a black frame, and the bare glass strip on the
// right is the frame's right side. FRAME_SIDE is the left frame's width (the
// strip's width, so both sides match); FRAME_VERT the top and bottom.
#define FRAME_SIDE    18
#define FRAME_VERT    20

// ===================== FIRMWARE =====================
#define FW_VERSION "2.25.0"

// Trial boot (2.18, ota.cpp): a new version is kept once Sage has accepted it
// and it has run this long without restarting...
#define OTA_TRIAL_KEEP_MS   120000
// ...and goes back to the last version if it can't reach Sage within this.
#define OTA_TRIAL_REACH_MS  300000

// ===================== FRAMES =====================
// Screens draw on a steady beat (anim.h, framePace): this often while
// something moves (a minute turning over, a fade, the hands spinning in)...
#define FRAME_FAST_MS   16
// ...and this often otherwise (the colon breathing, the seconds bar).
#define FRAME_CALM_MS   33
// loop() never sleeps longer than this between passes (buttons, haptics, Sage).
#define LOOP_IDLE_MS    6

// ===================== ENUMS =====================
// BTN_HOLD_OK is OK held for HOLD_OK_MS; a shorter press is BTN_OK on release.
#define HOLD_OK_MS 800
enum Button       { BTN_NONE, BTN_OK, BTN_UP, BTN_DOWN, BTN_LEFT, BTN_RIGHT, BTN_HOLD_OK };
// SCREEN_CARD shows a reminder or notification over whatever was on screen,
// and goes back to it when the card is answered or times out.
// The timer, stopwatch and world clock screens (2.7) are drawn in faces.cpp.
enum ScreenMode   { SCREEN_CLOCK, SCREEN_SYSTEM, SCREEN_SPOTIFY, SCREEN_TASKS, SCREEN_ALARM, SCREEN_CONNECTING, SCREEN_MEMORY, SCREEN_CARD,
                    SCREEN_TIMER, SCREEN_STOPWATCH, SCREEN_WORLD,
                    SCREEN_MISSED, SCREEN_RAIN, SCREEN_VOICE };   // 2.25: screens.cpp
enum CardKind     { CARD_SAGE, CARD_NOTE, CARD_CALL };
enum NeoMode      { NEO_WARM, NEO_COLOR, NEO_BREATHE, NEO_OFF, NEO_ALARM, NEO_AUTO, NEO_AURORA, NEO_COMET };
// How the clock screen shows the time (set in Sage, kept in flash). The first
// three are the classic styles; the rest are the smooth faces in faces.cpp.
// CLOCK_DEPTH (2.9) shows a photo with the time behind the person, drawn
// whole on the Pi and sent in strips; until a picture arrives (or when Sage
// goes quiet) it shows Monolith instead.
enum ClockStyle   { CLOCK_DIGITAL, CLOCK_MINIMAL, CLOCK_ANALOG,
                    CLOCK_MONOLITH, CLOCK_STACKED, CLOCK_NIGHTSTAND, CLOCK_DIAL,
                    CLOCK_DEPTH, CLOCK_HORIZON };   // 2.25: the sky at this time of day (faces_horizon.cpp)

// Alarms the clock rings by itself while it can't reach Sage.
#define MAX_LOCAL_ALARMS 8
#define LOCAL_RING_MINUTES 10
#define LOCAL_LATE_MINUTES 3    // an offline alarm still rings this many minutes late (the link can take ~35 s to be known dead)
// w is the day it next rings on, 0 Monday ... 6 Sunday, or -1 for any day.
// d is the days it repeats on (bit 0 Monday ... bit 6 Sunday); 0 rings once,
// on day w, and is then dropped. So a clock cut off from Sage for days still
// rings a weekday alarm every weekday.
struct LocalAlarm { uint8_t h, m; int8_t w; uint8_t d; };

// The alarm's sound, chosen per alarm in Sage (ALARM_RING's "tone"). The
// sounds themselves are in tones.h.
enum AlarmTone    { TONE_PULSE, TONE_CLASSIC, TONE_RISING, TONE_CHIRP,
                    TONE_CHIME, TONE_DAWN, TONE_MELODY, TONE_URGENT, TONE_COUNT };
// The timer kept by Sage (TIMER's "state").
enum ToolState    { TOOL_IDLE, TOOL_RUNNING, TOOL_PAUSED, TOOL_DONE };
#define MAX_WORLD_CLOCKS 3
#define STOPWATCH_LAPS   4
#define MAX_MISSED       3    // apps on the Missed screen (MISSED)
#define RAIN_HOURS       12   // bars on the Rain screen (RAIN)
struct MissedApp { char app[20]; char text[40]; uint8_t n; uint8_t r, g, b; };

// What the case window shows and how the faces use it (FIT from Sage, kept in
// flash except for `test`). l/r/t/b: columns and rows hidden on each side.
struct ScreenFit {
  int8_t l = SCREEN_WIN_L, r = SCREEN_WIN_R, t = SCREEN_WIN_T, b = SCREEN_WIN_B;
  bool frame  = false;   // Even Frame: faces on a card inside a black frame
  bool island = true;    // the island on the card's right edge (alarm, music, timer)
  bool test   = false;   // showing the Fit test pattern (not saved)
};
// The card the clock faces draw on, in panel pixels.
struct FitCard { int x, y, w, h; };

// ===================== CENTRAL STATE STRUCT =====================
struct LumoState {
  uint8_t  h = 0, m = 0;
  char     weekday[8] = "---";
  char     date[12]   = "--";
  float    temp_c = 0.0f;
  char     weather_icon[12] = "clear";
  char     sp_title[64]  = "";
  char     sp_artist[64] = "";
  uint32_t sp_progress_ms = 0;
  uint32_t sp_duration_ms = 0;
  uint32_t sp_at          = 0;   // millis() when sp_progress_ms was right
  bool     sp_playing = false;
  // About the song, from Sage (SONG_INFO, LYRIC). Looked up, not heard: the
  // tempo is an estimate, so the light keeps the song's pace, not its beat.
  char     sp_genre[24] = "";
  uint16_t sp_bpm = 0;
  float    sp_energy = 0.5f;
  char     sp_facts[3][100];
  uint8_t  sp_fact_count = 0;
  bool     sp_lyrics = false;     // the song has timed lyrics
  char     sp_lyric[100] = "";    // the line being sung ("" between lines)
  NeoMode  neo_mode       = NEO_AUTO;
  uint8_t  neo_brightness = 100;
  uint16_t neo_hue        = 0;
  char    tasks[5][96];
  uint8_t task_count = 0;
  // 2.25: today's tally, the row chosen with LEFT / RIGHT (TASK_SEL; -1 none)
  // and the row just ticked (TASK_DONE; the list follows a moment later).
  uint8_t tasks_done  = 0, tasks_total = 0;
  int8_t  task_sel    = -1;
  int8_t  task_ticked = -1;
  unsigned long task_ticked_at = 0;
  bool    alarm_ringing = false;
  uint8_t alarm_h = 7, alarm_m = 0;
  bool    alarm_set = false;   // true when the Pi reports an upcoming alarm

  // The next day's alarms from Sage (ALARMS), rung here only while Sage is
  // out of reach; local_ringing says this ring is the clock's own.
  LocalAlarm local_alarms[MAX_LOCAL_ALARMS];
  uint8_t    local_alarm_count = 0;
  uint8_t    snooze_minutes    = 5;
  uint8_t    haptic_strength   = HAPTIC_STRENGTH;   // 0-100, set in Sage
  uint8_t    backlight         = BL_DEFAULT;        // screen brightness 0-100, set in Sage
  bool       backlight_off     = false;             // the BACKLIGHT test: dark until switched back on
  bool       local_ringing     = false;

  // How to show the time (from CLOCK).
  ClockStyle clock_style   = CLOCK_DIGITAL;
  bool       hour24        = false;
  bool       show_seconds  = true;
  char       zone2[16]     = "";     // a second time zone's name, "" for none
  int16_t    zone2_offset  = 0;      // its minutes ahead of local time
  int16_t    utc_off       = GMT_OFFSET_SEC / 60;   // local time's minutes ahead of UTC, as Sage last said

  // What the ringing alarm is called and how it sounds (ALARM_RING).
  char       alarm_label[28] = "";
  AlarmTone  alarm_tone      = TONE_PULSE;
  uint8_t    alarm_volume    = 80;     // 0..100
  // The timer and stopwatch run in Sage (TIMER, STOPWATCH); the clock counts
  // between messages from the millis() they arrived at.
  ToolState  tm_state    = TOOL_IDLE;
  uint32_t   tm_end      = 0;          // millis() when it runs out, while running
  uint32_t   tm_left_ms  = 0;          // while paused
  uint32_t   tm_total_ms = 0;
  char       tm_label[25] = "";
  bool       tm_focus    = false;      // 2.25: a focus session (or its break), not a plain timer
  bool       tm_break    = false;
  uint8_t    tm_session  = 0, tm_sessions = 0;
  bool       sw_running  = false;
  uint32_t   sw_base_ms  = 0;          // elapsed when sw_mark was taken
  uint32_t   sw_mark     = 0;
  uint32_t   sw_laps[STOPWATCH_LAPS];  // the last few laps' lengths, oldest first
  uint8_t    sw_lap_shown = 0;
  uint16_t   sw_lap_count = 0;
  // The World screen's places, as minutes ahead of the time here (WORLD).
  uint8_t    wc_count = 0;
  char       wc_name[MAX_WORLD_CLOCKS][16];
  int16_t    wc_offset[MAX_WORLD_CLOCKS];
  // Knocks for button presses and for notifications (HAPTICS), and night.
  bool       hap_buttons = true;
  bool       hap_notify  = true;
  bool       night       = false;
  uint8_t    night_backlight = 100;    // 2.25: the screen's brightness at night (never above the day's)
  bool       away        = false;      // nobody home (AWAY): the light row stays dark
  bool       light_press = true;       // the row answers button presses (LIGHTS "press")
  // The day's weather ahead (WEATHER); minutes of the day, -1 when unknown.
  bool       wx_day = false;           // wx_hi and wx_lo are known
  int8_t     wx_hi = 0, wx_lo = 0;
  int16_t    sun_up = -1, sun_down = -1;
  // The next event today (NEXT): its name, time, and millis() when it starts.
  bool       next_set = false;
  char       next_title[32] = "";
  uint8_t    next_h = 0, next_m = 0;
  uint32_t   next_at = 0;
  // A sunrise before an alarm (SUNRISE): millis() when the alarm rings.
  bool       sunrise = false;
  uint32_t   sunrise_end = 0, sunrise_total_ms = 0;
  // What came in while you were out (MISSED), newest app first.
  MissedApp  missed[MAX_MISSED];
  uint8_t    missed_count = 0;
  // Rain ahead (RAIN): percent chance for each hour from rain_h0.
  bool       rain = false;
  char       rain_title[32] = "";
  char       rain_note[48]  = "";
  uint8_t    rain_h0 = 0;
  uint8_t    rain_pct[RAIN_HOURS] = {0};
  // Pi 5 System Vitals
  float   cpu_temp = 0.0f;
  uint8_t cpu_pct  = 0;
  uint8_t ram_pct  = 0;
  uint8_t disk_pct = 0;

  // Phone Notifications Overlay
  bool          notif_active = false;
  // Labels for LEFT, OK and RIGHT under the card (ACTIONS from the Pi). While
  // any is set the card stays up; the Pi decides what the presses do.
  char          act_left[12]  = "";
  char          act_ok[12]    = "";
  char          act_right[12] = "";

  // Pairing: false until the Pi accepts DESK_TOKEN; refused after it says no.
  bool          paired = false;
  bool          pair_refused = false;
  char          notif_app[20]   = "";
  char          notif_title[32] = "";
  char          notif_body[120] = "";
  unsigned long notif_start     = 0;
  // The card's colour (the app's, from the Pi; 2.20) and how it is drawn:
  // a message from the phone, an incoming call, or Sage's own.
  uint8_t       notif_r = 255, notif_g = 159, notif_b = 67;
  CardKind      notif_kind = CARD_SAGE;

  // JARVIS Voice Companion State
  char          voice_state[16]    = "IDLE";
  char          voice_subtitle[120] = "";
  float         voice_volume       = 0.0f;

  // Memories Photo Frame
  char          mem_caption[24]    = "";

  // Dirty flags
  bool       flag_spotify_changed = false;
  bool       flag_tasks_changed   = false;
  bool       flag_system_changed  = false;
  bool       flag_card_changed    = false;
  bool       flag_clock_changed   = false;
  bool       flag_display_reset   = false;   // Sage: start the screen controller over (loose wire, white screen)
  bool       flag_screen_switch   = false;
  bool       flag_voice_changed   = false;
  bool       flag_memory_changed  = false;
  bool       flag_tools_changed   = false;
  bool       flag_info_changed    = false;   // MISSED or RAIN
  ScreenMode next_screen          = SCREEN_CLOCK;
};
