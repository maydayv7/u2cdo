#include "../input.h"
#include "../output.h"
#include "settings.h"
#include <assert.h>
#include <string.h>

u8 REGS[0x900] __attribute__((aligned(4)));
volatile u16 RING_LEVEL = 0xffff;
u8 PCT, FULL, SAVED, ALERTS_FLAG, REST_FLAG, MOTOR_HOLD;
u16 MV;
u32 TIMER;
extern u32 RAW_WORD, last_s, last_w, last_h;
extern u8 SETTINGS_FLAG;
static u8 report[19], answer[63];
static u32 led;

void ring_reset(void);
void settings_reset_for_test(void);
void main_poll(void);
void ring_tick(u32 mode, u32 pin, u8 *counter);
void battery_vendor_a(u8 *packet);
void battery_vendor_b(u8 *packet);
void rest_main_poll(void);
void stall_hook(void);
u32 battery_pct(u32 mv);
unsigned ring_level_now(void);

void stock_chords(void) {}
void stock_vendor_a(u8 *p) { (void)p; }
void stock_vendor_b(u8 *p) { (void)p; }
void stock_clear(u8 *p, u32 value, u32 n) { memset(p, value, n); }
void stock_send(u8 *p, u32 n, u32 interface) {
  assert(n == sizeof answer && interface == 2);
  memcpy(answer, p, n);
}
void led_driver(u32 mode, u32 pin, u8 *counter) {
  assert(pin == 7 && counter);
  led = mode;
}

u32 read_axis(u32 address) {
  (void)address;
  return 32768;
}
u32 read_buttons(u32 address) {
  assert(address == 0x84344c);
  return RAW_WORD;
}

int notify_input(int connection, int handle, u8 *value, int length) {
  assert(connection == 0x40 && handle == 0x1d && length == sizeof report);
  memcpy(report, value, sizeof report);
  return 0;
}
void finish_input(int result) { assert(result == 0); }

static void tick(void) {
  u8 counter = 0;
  TIMER += 3200000;
  main_poll();
  ring_tick(1, 7, &counter);
}

void test_runtime(void) {
  u8 effect[17] = {[2] = 11, [9] = 3, [12] = 100, [13] = 50, [14] = 255};
  u8 duration[64] = {0x81, 5, 0, 0x54, F_DURATION, 25};
  u8 intensity[64] = {0x81, 5, 0, 0x54, F_VIBRATION, 50};
  u8 brightness[64] = {0x81, 5, 0, 0x52, 2};
  u8 save[64] = {0x81, 5, 0, 0x53};
  u8 battery[64] = {0x81, 5, 0, 0x5b};
  u8 swap[64] = {0x81, 5, 0, 0x54, F_REMAP + 13, 12};
  u8 reserved[17] = {[2] = 11, [9] = 0x80, [10] = 5, [11] = 1};
  u8 counter = 0;
  u32 i;

  for (i = 1; i <= 5000; ++i)
    assert(battery_pct(i - 1) <= battery_pct(i) && battery_pct(i) <= 100);
  assert(battery_pct(3288) == 0 && battery_pct(3800) == 72 &&
         battery_pct(4120) == 100);

  SETTINGS_FLAG = ALERTS_FLAG = REST_FLAG = 1;
  SAVED = 0xff;
  PCT = 72;
  MV = 3800;
  settings_reset_for_test();
  ring_reset();
  tick();
  assert(led == 1 && ring_level_now() == 0);
  assert(rumble(effect) == 0 && last_s == 255 && last_w == 128 &&
         last_h == 255);
  battery_vendor_a(duration);
  battery_vendor_b(intensity);
  assert(rumble(effect) == 0 && last_s == 127 && last_w == 64 && last_h == 25);
  effect[14] = 0;
  assert(rumble(effect) == 0 && !last_s && !last_w && last_h == 1);
  assert(rumble(reserved) == 0);
  tick();
  assert(ring_level_now() == 0 && SAVED == 0xff);
  battery_vendor_a(brightness);
  tick();
  assert(REGS[0x780] & 2);
  assert(REGS[0x798] == 50 && SAVED == 0xff);
  battery_vendor_b(save);
  tick();
  assert(SAVED == 2);
  ring_reset();
  tick();
  assert(ring_level_now() == 2);
  ring_tick(2, 7, &counter);
  assert(led == 2 && !(REGS[0x780] & 2));

  // Holding both paddles must leave the brightness unchanged while A maps to B
  RAW_WORD = (3u << 25) | (1u << 13);
  battery_vendor_a(swap);
  tick();
  assert(send_input() == 0);
  assert(report[13] == 2 && report[18] == 5 && ring_level_now() == 2);
  battery_vendor_b(battery);
  assert(answer[0] == 0x5b && answer[1] == 72 &&
         (answer[2] | answer[3] << 8) == 3800);

  brightness[4] = 5;
  battery_vendor_a(brightness);
  for (i = 0; i < 20; ++i)
    tick();
  assert(!(REGS[0x780] & 2));
  PCT = 6;
  tick();
  u8 phase = REGS[0x780] & 2;
  tick();
  assert((REGS[0x780] & 2) != phase);
  PCT = 1;
  tick();
  assert(last_s == 200 && last_w == 200 && last_h == 20);
  for (i = 0; i < 4; ++i)
    tick();
  assert(last_s == 200 && last_h == 20);
  for (i = 0; i < 5; ++i)
    tick();
  assert(!last_s && !last_w);
  REGS[0x518] = 1;
  tick();
  assert(last_s == 200 && last_h == 20);
  for (i = 0; i < 150; ++i)
    tick();
  FULL = 1;
  tick();
  assert(last_s == 200 && last_h == 50);

  rest_main_poll();
  assert((REGS[0x622] & 0x80) && REGS[0x623] == 8);
  stall_hook();
  assert(REGS[0x6f] == 0);
  REGS[0x518] = 0;
  MOTOR_HOLD = 1;
  stall_hook();
  assert(REGS[0x6f] == 0);
  MOTOR_HOLD = 0;
  stall_hook();
  assert(REGS[0x6f] == 0x80 && !(REGS[0x620] & 1));
  assert(REGS[0x78] == 1 && REGS[0x79] == 0x20 && REGS[0x7a] == 0x10);
}
