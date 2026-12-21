#include "input.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static unsigned int lx, ly, rx, ry, lt, rt, raw;
static unsigned char report[19];
static int stage, status;

unsigned int remap_buttons(unsigned int value) { return value; }

unsigned int read_axis(unsigned int address) {
  switch (address) {
  case 0x8433ec:
    return lx;
  case 0x8433f6:
    return ly;
  case 0x8433e4:
    return rx;
  case 0x8433e6:
    return ry;
  case 0x84340e:
    return lt;
  case 0x8433e8:
    return rt;
  default:
    assert(0);
  }
}

unsigned int read_buttons(unsigned int address) {
  assert(address == 0x84344c);
  return raw;
}

int notify_input(int connection, int handle, unsigned char *value, int length) {
  assert(stage == 0 && connection == 0x40 && handle == 0x1d);
  assert(length == sizeof(report));
  memcpy(report, value, sizeof(report));
  stage = 1;
  return status;
}

void finish_input(int result) {
  assert(stage == 1 && result == status);
  stage = 2;
}

static void sample(unsigned int pressed) {
  stage = 0;
  raw = pressed;
  assert(send_input() == status && stage == 2);
  assert(!report[15] && !report[16] && !report[17]);
}

static unsigned int pair(int offset) {
  return report[offset] | (report[offset + 1] << 8);
}

static void test_buttons(void) {
  // Raw bit numbers for A, B, X, Y, LB, RB, View, Menu, Home, L3, R3
  const unsigned char source[] = {13, 12, 4, 5, 10, 11, 3, 0, 17, 1, 2};
  const unsigned char target[] = {0, 1, 3, 4, 6, 7, 10, 11, 12, 13, 14};
  const unsigned char directions[] = {0, 8, 9, 1, 5, 4, 6, 2, 10};
  const unsigned char paddles[] = {0, 1, 4, 5};

  for (unsigned int combo = 0; combo < (1u << sizeof(source)); ++combo) {
    unsigned int pressed = 0, wanted = 0;
    for (unsigned int i = 0; i < sizeof(source); ++i) {
      if (combo & (1u << i)) {
        pressed |= 1u << source[i];
        wanted |= 1u << target[i];
      }
    }
    for (unsigned int hat = 0; hat < sizeof(directions); ++hat) {
      for (unsigned int p = 0; p < sizeof(paddles); ++p) {
        sample(pressed | (directions[hat] << 6) | (p << 25));
        assert(report[12] == hat && pair(13) == wanted);
        assert(report[18] == paddles[p]);
      }
    }
  }

  // Digital triggers, remap controls and reserved bits stay out of gameplay
  sample(~(0x3fffu | (1u << 17) | (3u << 25)));
  assert(!report[12] && !pair(13) && !report[18]);
  sample(0);
  assert(!report[18]);
}

static void test_analog(void) {
  for (unsigned int i = 0; i <= 65535; ++i) {
    lx = i;
    ly = i ^ 0xaaaa;
    rx = (i + 12345) & 0xffff;
    ry = i ^ 0x5555;
    lt = i;
    rt = 65535 - i;
    sample(3u << 25);
    assert(pair(0) == 65535 - lx && pair(2) == ly);
    assert(pair(4) == 65535 - rx && pair(6) == ry);
    unsigned int level = i % 256;
    unsigned int expected = level * 4 + level / 64;
    assert(pair(8) == expected && pair(10) == 1023 - expected);
    assert(!report[12] && !pair(13) && report[18] == 5);
  }
}

static void emit_samples(void) {
  // The HID decoder checks these presses and the final release
  const unsigned int left = 1u << 26, right = 1u << 25;
  const unsigned int chord = left | right | (1u << 13) | (1u << 10);
  const unsigned int samples[] = {0, left, 0, right, 0, left | right, 0, chord};
  for (unsigned int i = 0; i < sizeof(samples) / sizeof(samples[0]); ++i) {
    sample(samples[i]);
    assert(fwrite(report, sizeof(report), 1, stdout) == 1);
  }
}

int main(void) {
  lx = rx = 0x7fff;
  ly = ry = 0x8000;
  const unsigned char neutral[19] = {0, 128, 0, 128, 0, 128, 0, 128};
  sample(0);
  assert(memcmp(report, neutral, sizeof(neutral)) == 0);
  emit_samples();
  test_buttons();
  test_analog();
  status = -1;
  sample(1u << 26);
  status = 7;
  sample(1u << 25);
  status = 0;
  sample(0);
  assert(!report[18]);
  return 0;
}
