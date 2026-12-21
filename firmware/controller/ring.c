#include "settings.h"

void motor_set(u32 strong, u32 weak, u32 hold);
void ring_command(u32 level, u32 save);

#define RING_LEVELS 6
#define RING_NORMAL 0xffff
#define ALERT_LEVEL 10
#define START_TICKS 15
#define CHARGE_MIN_TICKS 150
#define REPEAT_TICKS 1500
#define PULSE_STRENGTH 200
#define PULSE_SHORT 20
#define PULSE_LONG 50
#define PULSE_GAP 3
#define TICKS_10MS 160000

enum { ALERT_NONE, ALERT_CHARGING, ALERT_LOW, ALERT_VERY_LOW };

struct ring_state {
  u8 init, level, installed, phase, alert, save_wait, q_short, q_long;
  u8 gap, ext_prev, full_done;
  u16 charge_ticks, repeat;
  u32 stop_at, ticks;
};
typedef char ring_state_fits[sizeof(struct ring_state) <= 0x40 ? 1 : -1];

void led_driver(u32 mode, u32 pin, u8 *counter);
void save_settings(void);
void stock_chords(void);
void stock_vendor_a(u8 *p);
void stock_vendor_b(u8 *p);
void settings_poll(void);
void settings_vendor(u8 *p);
#ifdef HOST
#define BATTANS
#else
#define BATTANS __attribute__((section(".battans")))
#endif
void stock_send(u8 *data, u32 n, u32 interface);
void stock_clear(u8 *p, u32 value, u32 n);

#ifdef HOST
#include <string.h>
extern unsigned char REGS[];
extern volatile u16 RING_LEVEL;
extern u8 PCT, FULL, SAVED, ALERTS_FLAG;
extern u16 MV;
extern u32 TIMER;
static struct ring_state ring_s;
#define S ring_s
#define IO(a) (REGS + ((a) - 0x800000))
void ring_reset(void) { memset(&ring_s, 0, sizeof ring_s); }
unsigned ring_level_now(void) { return ring_s.level; }
#else
#define S (*(struct ring_state *)0x841640)
#define RING_LEVEL (*(volatile u16 *)0x8416d0)
#define PCT (*(volatile u8 *)0x843415)
#define FULL (*(volatile u8 *)0x843423)
#define MV (*(volatile u16 *)0x843424)
#define SAVED (*(volatile u8 *)0x843929)
#define ALERTS_FLAG (*(volatile u8 *)0x18ff0)
#define TIMER (*(volatile u32 *)0x800740)
#define IO(a) ((volatile u8 *)(a))
#endif

static const u16 ring_levels[RING_LEVELS] = {RING_NORMAL, 250, 50, 10, 1, 0};

void ring_command(u32 level, u32 save) {
  if (level < RING_LEVELS)
    S.level = level;
  if (save)
    S.save_wait = 1;
}

static void ring_init(void) {
  u32 i, saved = SAVED;

  S.init = 1;
  S.installed = 0;
  for (i = 0; i < RING_LEVELS; i++)
    if (ring_levels[i] == RING_LEVEL)
      S.installed = i;
  S.level = S.installed;
  if (saved >> 4 == S.installed && (saved & 15) < RING_LEVELS)
    S.level = saved & 15;
  S.ext_prev = *IO(0x800518) & 1;
}

void main_poll(void) {
  if (S.stop_at && (int)(TIMER - S.stop_at) >= 0) {
    S.stop_at = 0;
    motor_set(0, 0, 1);
  }
  settings_poll();
  stock_chords();
}

static void pulse_now(u32 hold) {
  motor_set(PULSE_STRENGTH, PULSE_STRENGTH, hold);
  S.stop_at = (TIMER + (hold - 5) * TICKS_10MS) | 1;
  S.gap = PULSE_GAP;
}

static void pulses(void) {
  if (S.stop_at) {
    return;
  } else if (S.gap) {
    S.gap = S.gap - 1;
  } else if (S.q_long) {
    S.q_long = 0;
    pulse_now(PULSE_LONG);
  } else if (S.q_short) {
    S.q_short = S.q_short - 1;
    pulse_now(PULSE_SHORT);
  }
}

static void alerts(void) {
  u32 ext = *IO(0x800518) & 1, full = FULL, pct = PCT, a = S.alert;

  if (ext && !S.ext_prev)
    S.q_short = 1;
  S.ext_prev = ext;
  if (!ext) {
    S.full_done = 0;
    S.charge_ticks = 0;
  } else if (!full) {
    if (S.charge_ticks < CHARGE_MIN_TICKS)
      S.charge_ticks = S.charge_ticks + 1;
  } else if (!S.full_done) {
    S.full_done = 1;
    if (S.charge_ticks >= CHARGE_MIN_TICKS)
      S.q_long = 1;
  }

  if (ext)
    a = full ? ALERT_NONE : ALERT_CHARGING;
  else if (S.ticks < START_TICKS)
    a = ALERT_NONE;
  else if (pct <= 1 || (a == ALERT_VERY_LOW && pct < 3))
    a = ALERT_VERY_LOW;
  else if (pct <= 6 || (a >= ALERT_LOW && pct < 9))
    a = ALERT_LOW;
  else
    a = ALERT_NONE;
  if (a == ALERT_VERY_LOW) {
    if (S.alert != ALERT_VERY_LOW || S.repeat >= REPEAT_TICKS) {
      S.q_short = 2;
      S.repeat = 0;
    }
    S.repeat = S.repeat + 1;
  }
  S.alert = a;
}

static void pwm_off(void) {
  volatile u8 *pwm = IO(0x800780), *pb = IO(0x800508);
  u32 v;

  pwm[0] &= ~2;
  v = pb[6];
  v |= 0x80;
  pb[6] = v;
}

static void pwm_on(u32 v) {
  volatile u8 *pwm = IO(0x800780), *pb = IO(0x800508);

  *(volatile u32 *)(pwm + 0x18) = 1000u << 16 | v;
  pwm[4] &= ~2;
  pwm[6] &= ~2;
  v = pwm[0];
  v |= 2;
  pwm[0] = v;
  pwm[0x30] &= ~8;
  pb[3] &= ~0x80;
  pb[0x4f] = 4;
  pb[6] &= ~0x80;
}

void ring_tick(u32 mode, u32 pin, u8 *counter) {
  u32 on, v, phase;

  if (!S.init)
    ring_init();
  S.ticks = S.ticks + 1;
  phase = S.phase;
  S.phase = phase + 1 < 10 ? phase + 1 : 0;

  if (ALERTS_FLAG == 1) {
    alerts();
    pulses();
  }
  if (S.save_wait) {
    S.save_wait = S.save_wait - 1;
    if (!S.save_wait) {
      SAVED = S.installed << 4 | S.level;
      save_settings();
    }
  }

  if (mode >= 2) {
    pwm_off();
    led_driver(mode, pin, counter);
    return;
  }
  on = mode == 1;
  if (S.alert == ALERT_CHARGING)
    on = phase < 5;
  else if (S.alert && on)
    on = phase & 1;
  v = ring_levels[S.level];
  // Keep low battery and charging visible even with the ring switched off
  if (S.alert && !v)
    v = ALERT_LEVEL;
  if (on && v == RING_NORMAL) {
    pwm_off();
    led_driver(1, pin, counter);
  } else if (on && v) {
    pwm_on(v);
  } else {
    pwm_off();
    led_driver(0, pin, counter);
  }
}

BATTANS static void battery_answer(u8 *p) {
  u8 r[64];
  u32 mv = MV;

  if (p[0] != 0x81 || p[1] != 5 || p[2] != 0 || p[3] != 0x5b)
    return;
  stock_clear(r, 0, 64);
  r[0] = 0x5b;
  r[1] = PCT;
  r[2] = mv;
  r[3] = mv >> 8;
  r[4] = FULL;
  r[5] = *IO(0x800518) & 1;
  stock_send(r, 63, 2);
}

static void ring_vendor(u8 *p) {
  if (p[0] != 0x81 || p[1] != 5 || p[2] != 0)
    return;
  if (p[3] == 0x52)
    ring_command(p[4], 0);
  else if (p[3] == 0x53)
    ring_command(0xff, 1);
  settings_vendor(p);
}

void vendor_a(u8 *p) {
  ring_vendor(p);
  stock_vendor_a(p);
}

void vendor_b(u8 *p) {
  ring_vendor(p);
  stock_vendor_b(p);
}

BATTANS void battery_vendor_a(u8 *p) {
  battery_answer(p);
  vendor_a(p);
}

BATTANS void battery_vendor_b(u8 *p) {
  battery_answer(p);
  vendor_b(p);
}
