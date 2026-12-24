// SPDX-License-Identifier: GPL-2.0-only
/* Built into Linux 6.1 on the TTL32 no-MMU expansion board. */
#include <linux/i2c-algo-bit.h>
#include <linux/init.h>
#include <linux/input.h>
#include <linux/io.h>
#include <linux/module.h>

#define I2C_LATCH ((void __iomem *)0x12000200)
#define I2C_SENSE ((void __iomem *)0x12000204)
#define SCL_BIT BIT(0)
#define SDA_BIT BIT(1)

#define PS2_DATA ((void __iomem *)0x12000300)
#define PS2_STATUS ((void __iomem *)0x12000304)
#define PS2_CLEAR ((void __iomem *)0x12000308)
#define RX_READY BIT(0)
#define RX_ERROR (BIT(1) | BIT(2))
#define FIFO_DEPTH 8

/* The adapter lock serializes bit operations. Preserve the other line's
 * command even when a slave is holding its physical level low.
 */
static void line(unsigned int mask, int release)
{
	u32 value = readl(I2C_LATCH);

	writel(release ? value | mask : value & ~mask, I2C_LATCH);
}

static void drive_scl(void *ctx, int release)
{
	line(SCL_BIT, release);
}

static void drive_sda(void *ctx, int release)
{
	line(SDA_BIT, release);
}

static int sense_scl(void *ctx)
{
	return !!(readl(I2C_SENSE) & SCL_BIT);
}

static int sense_sda(void *ctx)
{
	return !!(readl(I2C_SENSE) & SDA_BIT);
}

static struct i2c_algo_bit_data ttl_bits = {
	.setscl = drive_scl, .setsda = drive_sda,
	.getscl = sense_scl, .getsda = sense_sda,
	.udelay = 5, .timeout = HZ,
};

static struct i2c_adapter ttl_i2c = {
	.owner = THIS_MODULE,
	.name = "TTL32 open-drain I2C",
	.algo_data = &ttl_bits,
};

static int __init ttl_i2c_init(void)
{
	writel(SCL_BIT | SDA_BIT, I2C_LATCH);
	return i2c_bit_add_bus(&ttl_i2c);
}
device_initcall(ttl_i2c_init);

/* Untranslated Set 2. Bank 1 is the E0 prefix. The keyboard supplies
 * typematic make codes. No host commands, LED output or PS/2 mouse mode.
 */
static const u8 keys[2][256] = {
	[0] = {
		[0x01] = KEY_F9, [0x03] = KEY_F5, [0x04] = KEY_F3,
		[0x05] = KEY_F1, [0x06] = KEY_F2, [0x07] = KEY_F12,
		[0x09] = KEY_F10, [0x0a] = KEY_F8, [0x0b] = KEY_F6,
		[0x0c] = KEY_F4, [0x0d] = KEY_TAB, [0x0e] = KEY_GRAVE,
		[0x11] = KEY_LEFTALT, [0x12] = KEY_LEFTSHIFT,
		[0x14] = KEY_LEFTCTRL, [0x15] = KEY_Q, [0x16] = KEY_1,
		[0x1a] = KEY_Z, [0x1b] = KEY_S, [0x1c] = KEY_A,
		[0x1d] = KEY_W, [0x1e] = KEY_2, [0x21] = KEY_C,
		[0x22] = KEY_X, [0x23] = KEY_D, [0x24] = KEY_E,
		[0x25] = KEY_4, [0x26] = KEY_3, [0x29] = KEY_SPACE,
		[0x2a] = KEY_V, [0x2b] = KEY_F, [0x2c] = KEY_T,
		[0x2d] = KEY_R, [0x2e] = KEY_5, [0x31] = KEY_N,
		[0x32] = KEY_B, [0x33] = KEY_H, [0x34] = KEY_G,
		[0x35] = KEY_Y, [0x36] = KEY_6, [0x3a] = KEY_M,
		[0x3b] = KEY_J, [0x3c] = KEY_U, [0x3d] = KEY_7,
		[0x3e] = KEY_8, [0x41] = KEY_COMMA, [0x42] = KEY_K,
		[0x43] = KEY_I, [0x44] = KEY_O, [0x45] = KEY_0,
		[0x46] = KEY_9, [0x49] = KEY_DOT, [0x4a] = KEY_SLASH,
		[0x4b] = KEY_L, [0x4c] = KEY_SEMICOLON, [0x4d] = KEY_P,
		[0x4e] = KEY_MINUS, [0x52] = KEY_APOSTROPHE,
		[0x54] = KEY_LEFTBRACE, [0x55] = KEY_EQUAL,
		[0x58] = KEY_CAPSLOCK, [0x59] = KEY_RIGHTSHIFT,
		[0x5a] = KEY_ENTER, [0x5b] = KEY_RIGHTBRACE,
		[0x5d] = KEY_BACKSLASH, [0x61] = KEY_102ND,
		[0x66] = KEY_BACKSPACE, [0x69] = KEY_KP1, [0x6b] = KEY_KP4,
		[0x6c] = KEY_KP7, [0x70] = KEY_KP0, [0x71] = KEY_KPDOT,
		[0x72] = KEY_KP2, [0x73] = KEY_KP5, [0x74] = KEY_KP6,
		[0x75] = KEY_KP8, [0x76] = KEY_ESC, [0x77] = KEY_NUMLOCK,
		[0x78] = KEY_F11, [0x79] = KEY_KPPLUS, [0x7a] = KEY_KP3,
		[0x7b] = KEY_KPMINUS, [0x7c] = KEY_KPASTERISK,
		[0x7d] = KEY_KP9, [0x7e] = KEY_SCROLLLOCK, [0x83] = KEY_F7,
	},
	[1] = {
		[0x11] = KEY_RIGHTALT, [0x14] = KEY_RIGHTCTRL,
		[0x1f] = KEY_LEFTMETA, [0x27] = KEY_RIGHTMETA,
		[0x2f] = KEY_COMPOSE, [0x4a] = KEY_KPSLASH,
		[0x5a] = KEY_KPENTER, [0x69] = KEY_END, [0x6b] = KEY_LEFT,
		[0x6c] = KEY_HOME, [0x70] = KEY_INSERT, [0x71] = KEY_DELETE,
		[0x72] = KEY_DOWN, [0x74] = KEY_RIGHT, [0x75] = KEY_UP,
		[0x7a] = KEY_PAGEDOWN, [0x7c] = KEY_SYSRQ, [0x7d] = KEY_PAGEUP,
	},
};

static bool extended, releasing;
static u8 pause_pos;

static void reset_keys(struct input_dev *dev)
{
	unsigned int key;

	extended = releasing = false;
	pause_pos = 0;
	for_each_set_bit(key, dev->key, KEY_CNT)
		input_report_key(dev, key, 0);
	input_sync(dev);
}

static void key_byte(struct input_dev *dev, u8 byte)
{
	static const u8 pause[] = { 0xe1, 0x14, 0x77, 0xe1, 0xf0, 0x14, 0xf0, 0x77 };
	unsigned int key;

	if (pause_pos || byte == pause[0]) {
		if (byte != pause[pause_pos++]) {
			reset_keys(dev);
			return;
		}
		if (pause_pos == ARRAY_SIZE(pause)) {
			input_report_key(dev, KEY_PAUSE, 1);
			input_sync(dev);
			input_report_key(dev, KEY_PAUSE, 0);
			input_sync(dev);
			pause_pos = 0;
		}
		return;
	}
	switch (byte) {
	case 0xe0:
		extended = true;
		return;
	case 0xf0:
		releasing = true;
		return;
	case 0x00:
	case 0xaa:
	case 0xff:
		reset_keys(dev);
		return;
	}
	key = keys[extended][byte];
	input_event(dev, EV_MSC, MSC_SCAN, (extended << 8) | byte);
	if (key)
		input_event(dev, EV_KEY, key, releasing ? 0 : test_bit(key, dev->key) ? 2 : 1);
	input_sync(dev);
	extended = releasing = false;
}

static void ttl_poll(struct input_dev *dev)
{
	unsigned int i;

	for (i = 0; i < FIFO_DEPTH; i++) {
		u32 status = readl(PS2_STATUS);

		if (status & RX_ERROR) {
			/* A lost prefix or break could leave a modifier stuck. */
			for (i = 0; i < FIFO_DEPTH && (readl(PS2_STATUS) & RX_READY); i++)
				readl(PS2_DATA);
			writel(1, PS2_CLEAR);
			reset_keys(dev);
			return;
		}
		if (!(status & RX_READY))
			return;
		key_byte(dev, readl(PS2_DATA));
	}
}

static int __init ttl_keyboard_init(void)
{
	struct input_dev *dev = input_allocate_device();
	unsigned int bank, code;
	int ret;

	if (!dev)
		return -ENOMEM;
	dev->name = "TTL32 PS/2 keyboard";
	dev->phys = "ttl32/ps2";
	dev->id.bustype = BUS_I8042;
	for (bank = 0; bank < ARRAY_SIZE(keys); bank++)
		for (code = 0; code < ARRAY_SIZE(keys[bank]); code++)
			if (keys[bank][code])
				input_set_capability(dev, EV_KEY, keys[bank][code]);
	input_set_capability(dev, EV_KEY, KEY_PAUSE);
	input_set_capability(dev, EV_MSC, MSC_SCAN);
	ret = input_setup_polling(dev, ttl_poll);
	if (!ret) {
		input_set_poll_interval(dev, 10);
		ret = input_register_device(dev);
	}
	if (ret)
		input_free_device(dev);
	return ret;
}
device_initcall(ttl_keyboard_init);
