#include "output.h"

enum { max_strength = 100, max_ticks = 25 };

static unsigned int strength(unsigned int value) {
  return value > max_strength ? max_strength : value;
}

int bounded_rumble(const unsigned char *packet) {
  // Expect a three-byte ATT write header and an eight-byte report
  if (!packet || packet[2] != 11 || packet[3] != 0)
    return 0;

  const unsigned char *report = packet + 9;
  unsigned int mask = report[0];
  if (mask & 0xf0)
    return 0;

  unsigned int strong = (mask & 2) ? strength(report[3]) : 0;
  unsigned int weak = (mask & 1) ? strength(report[4]) : 0;
  unsigned int ticks = report[5];

  // A zero hold can leave the previous effect running
  if (!ticks || !(strong | weak))
    motor_set(0, 0, 1);
  else
    motor_set(strong, weak, ticks > max_ticks ? max_ticks : ticks);
  return 0;
}
