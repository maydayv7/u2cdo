#include "output.h"
#include <assert.h>
#include <stddef.h>
#include <stdio.h>

static unsigned int calls, strong, weak, ticks;

void motor_set(unsigned int left, unsigned int right, unsigned int hold) {
  ++calls;
  strong = left;
  weak = right;
  ticks = hold;
}

static void expect(const unsigned char *packet, unsigned int left,
                   unsigned int right, unsigned int hold) {
  calls = 0;
  assert(bounded_rumble(packet) == 0);
  assert(calls == 1);
  assert(strong == left && weak == right && ticks == hold);
}

static void ignore(const unsigned char *packet) {
  calls = 0;
  assert(bounded_rumble(packet) == 0);
  assert(calls == 0);
}

static void emit_samples(unsigned char *packet) {
  // Include the motor call so the HID decoder can check each effect
  unsigned char *report = packet + 9;
  const unsigned char durations[] = {0, 10, 255};
  for (unsigned int mask = 0; mask < 16; ++mask) {
    report[0] = mask;
    for (unsigned int i = 0; i < sizeof(durations); ++i) {
      report[5] = durations[i];
      calls = 0;
      assert(ignore_output(packet) == 0 && calls == 0);
      assert(bounded_rumble(packet) == 0 && calls == 1);
      assert(strong <= 100 && weak <= 100 && ticks <= 25);
      const unsigned char motors[] = {strong, weak, ticks};
      assert(fwrite(report, 8, 1, stdout) == 1);
      assert(fwrite(motors, sizeof(motors), 1, stdout) == 1);
    }
  }
}

int main(void) {
  unsigned char packet[] = {
      0, 15, 11, 0,  4,  0,  0x52, 0, 0, // ATT Write Command
      3, 97, 98, 80, 40, 10, 17,   4,
  };
  unsigned char *report = packet + 9;
  assert(ignore_output(NULL) == 0);
  assert(ignore_output(packet) == 0);
  assert(calls == 0);

  ignore(NULL);
  for (unsigned int len = 0; len <= 0xffff; ++len) {
    unsigned char header[] = {0, 15, len & 0xff, len >> 8};
    if (len != 11)
      ignore(header);
  }

  for (unsigned int mask = 0; mask <= 255; ++mask) {
    report[0] = mask;
    if (mask >= 16)
      ignore(packet);
    else if ((mask & 3) == 0)
      expect(packet, 0, 0, 1);
    else
      expect(packet, mask & 2 ? 80 : 0, mask & 1 ? 40 : 0, 10);
  }

  emit_samples(packet);
  report[0] = 3;
  for (unsigned int level = 0; level <= 255; ++level) {
    report[3] = level;
    report[4] = 255 - level;
    unsigned int left = report[3] < 100 ? report[3] : 100;
    unsigned int right = report[4] < 100 ? report[4] : 100;
    for (unsigned int duration = 0; duration <= 255; ++duration) {
      report[5] = duration;
      if (!duration)
        expect(packet, 0, 0, 1);
      else
        expect(packet, left, right, duration < 25 ? duration : 25);
    }
  }

  report[3] = report[4] = 255;
  for (int i = 0; i < 1000; ++i)
    expect(packet, 100, 100, 25);
  report[3] = report[4] = 0;
  expect(packet, 0, 0, 1);
  return 0;
}
