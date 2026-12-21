typedef unsigned char u8;
typedef unsigned int u32;

// Each step on the discharge curve spans 64 mV starting at 3288 mV
static const u8 PCT_AT[15] = {0,  1,  8,  15, 27, 47,  57, 64,
                              72, 78, 84, 90, 95, 100, 100};

u32 battery_pct(u32 mv) {
  u32 d, i;

  if (mv <= 3288)
    return 0;
  d = mv - 3288;
  i = d >> 6;
  if (i >= 14)
    return 100;
  return PCT_AT[i] + ((PCT_AT[i + 1] - PCT_AT[i]) * (d & 63) >> 6);
}
