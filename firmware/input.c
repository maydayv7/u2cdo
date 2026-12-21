#include "input.h"

unsigned int remap_buttons(unsigned int raw);

#ifndef HOST_TEST
static unsigned int read_axis(unsigned int address) {
  return *(const volatile unsigned short *)address;
}

static unsigned int read_buttons(unsigned int address) {
  return *(const volatile unsigned int *)address;
}
#endif

static void put_pair(unsigned char *out, unsigned int value) {
  out[0] = value;
  out[1] = value >> 8;
}

static unsigned int trigger(unsigned int sample) {
  unsigned int level = sample & 255;
  return (level << 2) | (level >> 6);
}

static unsigned int buttons(unsigned int raw) {
  unsigned int face =
      ((raw >> 13) & 1) | ((raw >> 11) & 2) | ((raw >> 1) & 0x18);
  unsigned int shoulders = (raw >> 4) & 0xc0;
  unsigned int menu = ((raw & 8) << 7) | ((raw & 1) << 11);
  unsigned int home = (raw >> 5) & 0x1000;
  unsigned int clicks = (raw & 6) << 12;
  return face | shoulders | menu | home | clicks;
}

int send_input(void) {
  // The direction nibble runs right, left, down, up in bit order
  static const unsigned char hat[16] = {0, 3, 7, 3, 5, 4, 6, 4,
                                        1, 2, 8, 2, 1, 2, 6, 2};
  // Read before onboard remapping so a paddle cannot also inject a face button
  unsigned int raw = read_buttons(0x84344c);
  unsigned char report[19];
  raw = remap_buttons(raw);

  put_pair(report, 0xffff - read_axis(0x8433ec));
  put_pair(report + 2, read_axis(0x8433f6));
  put_pair(report + 4, 0xffff - read_axis(0x8433e4));
  put_pair(report + 6, read_axis(0x8433e6));
  put_pair(report + 8, trigger(read_axis(0x84340e)));
  put_pair(report + 10, trigger(read_axis(0x8433e8)));
  report[12] = hat[(raw >> 6) & 15];
  put_pair(report + 13, buttons(raw));
  report[15] = 0;
  report[16] = 0; // An active onboard profile can hide the paddles from games
  report[17] = 0;
  report[18] = ((raw >> 25) & 1) | ((raw >> 24) & 4); // R4 and L4

  // The GATT report reference carries ID 1
  int status = notify_input(0x40, 0x1d, report, sizeof(report));
  finish_input(status);
  return status;
}
