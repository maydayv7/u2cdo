typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;

// The watchdog counts 2^18 clock cycles per unit, about three seconds at 48 MHz
#define WD_UNITS 549
#define WD_FEED 8
#ifndef STALL_MS
#define STALL_MS 1
#endif
#define SCLK_PER_MS 48000

void motor_set(u32 strong, u32 weak, u32 hold);
void main_poll(void);

#ifdef HOST
extern unsigned char REGS[];
extern u8 REST_FLAG, MOTOR_HOLD;
#define IO(a) (REGS + ((a) - 0x800000))
#define TNOP()
#else
#define REST_FLAG (*(volatile u8 *)0x18ff2)
#define MOTOR_HOLD (*(volatile u8 *)0x8434f1)
#define IO(a) ((volatile u8 *)(a))
#define TNOP() asm volatile("tnop")
#endif
#define TIMERS IO(0x800620)
#define OPAQUE(p) asm("" : "+r"(p))

void rest_poll(void) {
  volatile u8 *t = TIMERS;

  if (REST_FLAG != 1)
    return;
  if (!(t[2] & 0x80)) {
    *(volatile u32 *)(t + 0x18) = 0;
    *(volatile u32 *)t = (*(volatile u32 *)t & ~(0x3fffu << 9) & 0x00ffffff) |
                         WD_UNITS << 9 | 1 << 6 | 1u << 23;
  }
  t[3] = WD_FEED;
}

void rest_main_poll(void) {
  rest_poll();
  main_poll();
}

void stall_hook(void) {
  volatile u8 *t = TIMERS, *lo = IO(0x800060);

  motor_set(0, 0, 0);
  if (STALL_MS == 0 || (*IO(0x800518) & 1) || MOTOR_HOLD)
    return;
  // Timer 0 wakes the CPU if no radio interrupt arrives first
  OPAQUE(t);
  OPAQUE(lo);
  *(volatile u32 *)(lo + 0x18) = 1 << 20 | 1 << 13 | 1;
  *(volatile u32 *)(t + 0x10) = 0;
  *(volatile u32 *)(t + 4) = STALL_MS * SCLK_PER_MS;
  t[3] = 1;
  t[0] |= 1;
  lo[0xf] = 0x80;
  TNOP();
  TNOP();
  TNOP();
  TNOP();
  t[3] = 1;
  t[0] &= ~1;
}
