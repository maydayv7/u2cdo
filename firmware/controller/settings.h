typedef unsigned char u8;
typedef unsigned short u16;
typedef unsigned int u32;

#define SECTOR 0x7a000
#define RECORD_SIZE 36
#define REMAP_SIZE 14

enum {
  F_DZ_L,
  F_DZ_R,
  F_OUTER_L,
  F_OUTER_R,
  F_CURVE_L,
  F_CURVE_R,
  F_INVERT,
  F_LT_START,
  F_LT_END,
  F_RT_START,
  F_RT_END,
  F_VIBRATION,
  F_IDLE_MIN,
  F_BUZZ,
  F_REMAP,
  F_DURATION = F_REMAP + REMAP_SIZE,
  F_COUNT
};

struct settings {
  u32 magic;
  u8 version;
  u8 f[F_COUNT];
  u8 crc[2];
  u8 loaded, save, reset, was_connected;
  u8 stick_custom[2], triggers_custom, remap_custom;
  u8 dz_changed, unplug_wait, map_changed;
  u32 map_pending[2];
  u16 reference[4];
};
