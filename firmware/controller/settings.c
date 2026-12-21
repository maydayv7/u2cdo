#include "settings.h"

#define MAGIC 0x53433255
#define VERSION 2

void motor_set(u32 strong, u32 weak, u32 hold);
u32 stock_limit(int x, int y);
u32 stock_isqrt(u32 v);
void stock_scan(u32 *word, u8 *lt, u8 *rt);
void stock_save_mappings(void);
void save_settings(void);
void stock_idle(void);
int stock_connected_bt(void);
int stock_connected_24g(void);
void stock_da58(u32 a);
void stock_reboot(void);
void stock_sweep(void);

#ifdef HOST
#include <string.h>
struct settings settings_ram;
u16 IDLE_LIMIT;
void flash_unlock(void);
void flash_erase(u32 addr);
void flash_write(u32 addr, u32 n, u8 *data);
void flash_read(u32 addr, u32 n, u8 *data);
u32 stock_crc(u8 *p, u32 n);
extern u8 DZ_OFF, RECORD_DZ, MAP_TABLE[], PD, SETTINGS_FLAG;
extern u16 IDLE_COUNT, STICK_LX, STICK_LY, STICK_RX, STICK_RY;
extern u32 RAW_WORD;
extern u32 MAP_R4_A, MAP_R4_B, MAP_L4_A, MAP_L4_B;
#define S settings_ram
void settings_reset_for_test(void) {
  memset(&S, 0, sizeof S);
  IDLE_LIMIT = 0;
}
#else
void flash_unlock(void);
void flash_erase(u32 addr);
u32 stock_crc(u8 *p, u32 n);
#define DZ_OFF (*(volatile u8 *)0x8433d6)
#define RECORD_DZ (*(volatile u8 *)0x843916)
#define MAP_R4_A (*(volatile u32 *)0x84346c)
#define MAP_L4_A (*(volatile u32 *)0x843464)
#define MAP_R4_B (*(volatile u32 *)0x843460)
#define MAP_L4_B (*(volatile u32 *)0x843474)
#define MAP_TABLE ((u8 *)0x843874)
#define IDLE_COUNT (*(volatile u16 *)0x843438)
#define STICK_LX (*(volatile u16 *)0x8433ec)
#define STICK_LY (*(volatile u16 *)0x8433f6)
#define STICK_RX (*(volatile u16 *)0x8433e4)
#define STICK_RY (*(volatile u16 *)0x8433e6)
#define RAW_WORD (*(volatile u32 *)0x84344c)
#define PD (*(volatile u8 *)0x800518)
#define SETTINGS_FLAG (*(volatile u8 *)0x18ff1)
#define flash_write(a, n, d)                                                   \
  ((void (*)(u32, u32, u8 *)) * (volatile u32 *)0x842e3c)(a, n, d)
#define flash_read(a, n, d)                                                    \
  ((void (*)(u32, u32, u8 *)) * (volatile u32 *)0x842e50)(a, n, d)
#define S (*(struct settings *)0x841680)
#define IDLE_LIMIT (*(volatile u16 *)0x8416ce)
typedef char settings_fit[sizeof(struct settings) <= 0x4e ? 1 : -1];
#endif

static const u8 low[F_REMAP] = {0, 0, 70, 70, 0, 0, 0, 0, 60, 0, 60, 0, 1, 0};
static const u8 high[F_REMAP] = {30, 30,  100, 100, 2,   2,  15,
                                 40, 100, 40,  100, 100, 60, 1};
static const u8 defaults[F_REMAP] = {14, 14,  100, 100, 0,   0,  0,
                                     0,  100, 0,   100, 100, 15, 1};

static int valid(u32 field, u32 v) {
  if (field >= F_COUNT)
    return 0;
  if (field == F_DURATION)
    return v > 0 && v <= 255;
  if (field >= F_REMAP)
    return v < REMAP_SIZE || v == 0xff;
  return v >= low[field] && v <= high[field];
}

static void set_defaults(void) {
  u32 i;

  for (i = 0; i < F_REMAP; i++)
    S.f[i] = defaults[i];
  for (i = 0; i < REMAP_SIZE; i++)
    S.f[F_REMAP + i] = i;
  S.f[F_DURATION] = 255;
}

static void changed(void) {
  u32 i;

  IDLE_LIMIT = S.f[F_IDLE_MIN] * 600 - 1;
  for (i = 0; i < 2; i++)
    S.stick_custom[i] = S.f[F_DZ_L + i] != 14 || S.f[F_OUTER_L + i] != 100 ||
                        S.f[F_CURVE_L + i] || (S.f[F_INVERT] >> (2 * i) & 3);
  S.triggers_custom = S.f[F_LT_START] || S.f[F_RT_START] ||
                      S.f[F_LT_END] != 100 || S.f[F_RT_END] != 100;
  S.remap_custom = 0;
  for (i = 0; i < REMAP_SIZE; i++)
    if (S.f[F_REMAP + i] != i)
      S.remap_custom = 1;
}

static int stored_ok(void) {
  u8 *r = (u8 *)&S;
  u32 c = stock_crc(r, RECORD_SIZE - 2), i;

  if (S.magic != MAGIC || S.version != VERSION)
    return 0;
  if (r[RECORD_SIZE - 2] != (c & 0xff) || r[RECORD_SIZE - 1] != c >> 8)
    return 0;
  for (i = 0; i < F_COUNT; i++)
    if (!valid(i, S.f[i]))
      return 0;
  return 1;
}

static void set_mapping(u32 l4, u32 mask) {
  u8 *t = MAP_TABLE;

  if (l4) {
    mask = mask ? mask : 1u << 26;
    t[147] = mask;
    *(u32 *)(t + 148) = (*(u32 *)(t + 148) & 0xff000000) | mask >> 8;
    t[151] = 0;
  } else {
    mask = mask ? mask : 1u << 25;
    *(u16 *)(t + 134) = mask;
    *(u16 *)(t + 136) = mask >> 16;
    t[138] = 0;
  }
  S.map_pending[l4] = mask;
  S.map_changed |= 1 << l4;
}

static void set_dead_zone_off(u32 off) {
  DZ_OFF = off;
  S.dz_changed = 1;
}

static void load(void) {
  flash_read(SECTOR, RECORD_SIZE, (u8 *)&S);
  if (!stored_ok())
    set_defaults();
  changed();
  DZ_OFF = RECORD_DZ == 1;
  S.loaded = 1;
}

static void store(void) {
  u8 *r = (u8 *)&S;
  u32 c;

  S.magic = MAGIC;
  S.version = VERSION;
  c = stock_crc(r, RECORD_SIZE - 2);
  r[RECORD_SIZE - 2] = c;
  r[RECORD_SIZE - 1] = c >> 8;
  flash_unlock();
  flash_erase(SECTOR);
  flash_write(SECTOR, RECORD_SIZE, r);
}

void settings_poll(void) {
  if (SETTINGS_FLAG != 1)
    return;
  if (!S.loaded) {
    load();
    return;
  }
  if (S.reset) {
    S.reset = 0;
    set_defaults();
    changed();
    set_mapping(0, 0);
    set_mapping(1, 0);
    set_dead_zone_off(0);
    S.save = 1;
  }
  // Apply both paddle maps together so a save cannot leave cable and Bluetooth
  // out of sync
  if (S.save) {
    S.save = 0;
    store();
    if (S.map_changed & 1)
      MAP_R4_A = MAP_R4_B = S.map_pending[0];
    if (S.map_changed & 2)
      MAP_L4_A = MAP_L4_B = S.map_pending[1];
    S.map_changed = 0;
    stock_save_mappings();
    if (S.dz_changed) {
      S.dz_changed = 0;
      RECORD_DZ = DZ_OFF;
      save_settings();
    }
  }
}

void settings_vendor(u8 *p) {
  if (!S.loaded || p[0] != 0x81 || p[1] != 5 || p[2] != 0)
    return;
  if (p[3] == 0x54) {
    if (valid(p[4], p[5])) {
      S.f[p[4]] = p[5];
      changed();
    }
  } else if (p[3] == 0x55) {
    S.save = 1;
  } else if (p[3] == 0x56) {
    S.reset = 1;
  } else if (p[3] == 0x57) {
    u32 mask = p[5] | p[6] << 8 | (u32)p[7] << 16 | (u32)p[8] << 24;
    if (p[4] < 2 && mask <= 0xffff)
      set_mapping(p[4], mask);
  } else if (p[3] == 0x58) {
    if (p[4] < 2)
      set_dead_zone_off(p[4]);
  } else if (p[3] == 0x5a) {
    S.map_changed = 0;
    S.dz_changed = 0;
    S.loaded = 0;
  }
}

#define FULL 32767
#define BIGGEST 46340

static int limit(int v) {
  return v > BIGGEST ? BIGGEST : v < -BIGGEST ? -BIGGEST : v;
}

static u32 axis(int v, u32 m, u32 r, u32 invert) {
  u32 a = (v < 0 ? -v : v) * m / r;
  int o = v < 0 ? 0x7fff - (int)a : 0x7fff + (int)a;

  o = o > 0xffff ? 0xffff : o < 0 ? 0 : o;
  return invert ? 0xffff - o : o;
}

u32 stick_shape(int x, int y, u32 side) {
  u32 dz = DZ_OFF == 1 ? 0 : S.f[F_DZ_L + side] * FULL / 100;
  u32 outer = S.f[F_OUTER_L + side] * FULL / 100, r, m,
      inv = S.f[F_INVERT] >> (2 * side);

  x = limit(x);
  y = limit(y);
  r = stock_isqrt((u32)(x * x) + (u32)(y * y));
  if (r <= dz) {
    r = 1;
    m = 0;
  } else {
    m = (r - dz) * FULL / (outer - dz);
    if (m > 0xffff)
      m = 0xffff;
    if (m < FULL) {
      u32 sq = m * m / (2 * FULL);
      if (S.f[F_CURVE_L + side] == 1)
        m = m / 2 + sq;
      else if (S.f[F_CURVE_L + side] == 2)
        m = m + m / 2 - sq;
    }
  }
  return axis(x, m, r, inv & 1) | axis(y, m, r, inv & 2) << 16;
}

u32 stick_left(int x, int y) {
  return S.stick_custom[0] ? stick_shape(x, y, 0) : stock_limit(x, y);
}

u32 stick_right(int x, int y) {
  return S.stick_custom[1] ? stick_shape(x, y, 1) : stock_limit(x, y);
}

static u32 trigger(u32 v, u32 start, u32 end) {
  u32 lo = start * 255 / 100, hi = end * 255 / 100;

  return v <= lo ? 0 : v >= hi ? 255 : (v - lo) * 255 / (hi - lo);
}

u32 remap_buttons(u32 w) {
  if (S.remap_custom) {
    u32 out = w & ~((1u << REMAP_SIZE) - 1), i;
    for (i = 0; i < REMAP_SIZE; i++)
      if ((w >> i & 1) && S.f[F_REMAP + i] != 0xff)
        out |= 1u << S.f[F_REMAP + i];
    return out;
  }
  return w;
}

void scan_hook(u32 *word, u8 *lt, u8 *rt) {
  if (S.triggers_custom) {
    *lt = trigger(*lt, S.f[F_LT_START], S.f[F_LT_END]);
    *rt = trigger(*rt, S.f[F_RT_START], S.f[F_RT_END]);
  }
  *word = remap_buttons(*word);
  stock_scan(word, lt, rt);
}

void game_motor(u32 strong, u32 weak, u32 hold) {
  if (S.loaded) {
    // Wired games pass zero for hold and send their own stop command
    if (hold > S.f[F_DURATION])
      hold = S.f[F_DURATION];
    strong = strong * S.f[F_VIBRATION] / 100;
    weak = weak * S.f[F_VIBRATION] / 100;
  }
  if (hold && !(strong | weak))
    hold = 1;
  motor_set(strong, weak, hold);
}

void connect_buzz(u32 strong, u32 weak, u32 hold) {
  if (!S.loaded || S.f[F_BUZZ])
    motor_set(strong, weak, hold);
}

#define MOVED 0x1000

void idle_task(void) {
  static volatile u16 *const sticks[4] = {&STICK_LX, &STICK_LY, &STICK_RX,
                                          &STICK_RY};
  u32 connected = stock_connected_bt() || stock_connected_24g(), change = 0, i;

  for (i = 0; i < 4; i++) {
    u32 d = *sticks[i] - S.reference[i] + MOVED;
    if (d > 2 * MOVED)
      change = 1;
  }
  if (change)
    for (i = 0; i < 4; i++)
      S.reference[i] = *sticks[i];
  // A lost link should get the full search window even after a long idle period
  if ((change && connected) || (!connected && S.was_connected))
    IDLE_COUNT = 0;
  S.was_connected = connected;
  if (S.unplug_wait) {
    S.unplug_wait = S.unplug_wait - 1;
    if (!(PD & 1))
      stock_reboot();
  }
  stock_idle();
}

void unplug_task(u32 a) {
  stock_da58(a);
  if (RAW_WORD >> 28 & 1)
    S.unplug_wait = 5;
}

int no_write(u8 *p) {
  (void)p;
  return 0;
}

void two_sweeps(void) {
  stock_sweep();
  stock_sweep();
}
