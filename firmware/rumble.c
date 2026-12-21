#include "output.h"

__attribute__((noinline)) static unsigned int strength(unsigned int value) {
  // Xbox magnitudes are percentages and the motor setter takes a byte
  return value >= 100 ? 255 : (value * 255 + 50) / 100;
}

int rumble(const unsigned char *packet) {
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
    game_motor(0, 0, 1);
  else
    game_motor(strong, weak, ticks);
  return 0;
}
