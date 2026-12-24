#ifndef TTL32_HC_SD_H
#define TTL32_HC_SD_H

/*
 * Freestanding SPI mode 0 SDHC / SDXC driver, one 512-byte sector at a time.
 * Callers serialize operations, including initialization. Override HC_SD_IN
 * and HC_SD_OUT together for ioread32/iowrite32 or a pin test. Offsets are
 * bytes. Only high-capacity (sector-addressed) cards are accepted.
 *  0 success, -1 timeout, -2 invalid response, -3 CRC, -4 unsupported card.
 */
#ifndef HC_SD_IN
#define HC_SD_REG(off) (*(volatile unsigned int *)(unsigned long)(0x12000100u + (off)))
#define HC_SD_IN(off) HC_SD_REG(off)
#define HC_SD_OUT(off, v) (HC_SD_REG(off) = (v))
#endif

static inline int hc_sd_idle(void)
{
    unsigned int poll;
    for (poll = 0; poll < 1024; ++poll)
        if (!(HC_SD_IN(4) & 1u))
            return 0;
    return -1;
}

static inline int hc_sd_byte(unsigned int value)
{
    if (hc_sd_idle())
        return -1;
    HC_SD_OUT(0, value & 255u);
    if (hc_sd_idle())
        return -1;
    return (int)(HC_SD_IN(0) & 255u);
}

static inline int hc_sd_release(int result)
{
    if (hc_sd_idle())
        return -1;
    HC_SD_OUT(8, 1);
    /* Keep DI high and provide eight more clocks before stopping. */
    return hc_sd_byte(255) < 0 ? -1 : result;
}

static inline int hc_sd_ready(void)
{
    unsigned int count;
    int value;
    for (count = 0; count < 4096; ++count) {
        value = hc_sd_byte(255);
        if (value < 0 || value == 255)
            return value < 0 ? -1 : 0;
    }
    return -1;
}

/* Leave CS asserted so that extended responses and data share this frame.
 * SPI CRC checking is disabled at reset except for CMD0 and CMD8. */
static inline int hc_sd_command(unsigned int cmd, unsigned int arg)
{
    unsigned int i, crc = cmd == 0 ? 0x95 : (cmd == 8 ? 0x87 : 1);
    int value;
    if (hc_sd_idle())
        return -1;
    HC_SD_OUT(8, 0);
    if (hc_sd_ready() || hc_sd_byte(0x40 | cmd) < 0)
        return -1;
    for (i = 4; i; --i)
        if (hc_sd_byte(arg >> (8 * (i - 1))) < 0)
            return -1;
    if (hc_sd_byte(crc) < 0)
        return -1;
    for (i = 0; i < 10; ++i) {
        value = hc_sd_byte(255);
        if (value < 128)
            return value;
    }
    return -1;
}

static inline int hc_sd_extended(unsigned int *response)
{
    unsigned int i;
    int value;
    *response = 0;
    for (i = 0; i < 4; ++i) {
        value = hc_sd_byte(255);
        if (value < 0)
            return -1;
        *response = (*response << 8) | (unsigned int)value;
    }
    return 0;
}

static inline int hc_sd_init(void)
{
    unsigned int i, status;
    int r;
    /* The 500 kHz board supplies 250 kHz SCK. Start after card power settles. */
    if (hc_sd_idle())
        return -1;
    HC_SD_OUT(8, 1);
    for (i = 0; i < 10; ++i)
        if (hc_sd_byte(255) < 0)
            return -1;
    r = hc_sd_release(hc_sd_command(0, 0));
    if (r != 1)
        return r < 0 ? r : -2;
    r = hc_sd_command(8, 0x1aa);
    if (r != 1)
        return hc_sd_release(r < 0 ? r : -4);
    if (hc_sd_extended(&status))
        return hc_sd_release(-1);
    r = hc_sd_release((status & 0xfff) == 0x1aa ? 0 : -4);
    if (r)
        return r;
    for (i = 0; i < 256; ++i) {
        r = hc_sd_release(hc_sd_command(55, 0));
        if (r != 1 && r != 0)
            return r < 0 ? r : -2;
        r = hc_sd_release(hc_sd_command(41, 0x40000000));
        if (!r)
            break;
        if (r != 1)
            return r < 0 ? r : -2;
    }
    if (i == 256)
        return -1;
    r = hc_sd_command(58, 0);
    if (r)
        return hc_sd_release(r < 0 ? r : -2);
    if (hc_sd_extended(&status))
        return hc_sd_release(-1);
    return hc_sd_release((status & 0xc0000000u) == 0xc0000000u ? 0 : -4);
}

/* CRC-16/CCITT, initial value zero, no reflection. */
static inline unsigned int hc_sd_crc(unsigned int crc, unsigned int byte)
{
    unsigned int x = byte ^ (crc >> 8);
    x ^= x >> 4;
    return ((crc << 8) ^ (x << 12) ^ (x << 5) ^ x) & 0xffff;
}

static inline int hc_sd_data(unsigned int cmd, unsigned int arg, unsigned char *buf,
                             unsigned int bytes)
{
    unsigned int i, crc = 0;
    int hi, lo, r = hc_sd_command(cmd, arg);
    if (r)
        return hc_sd_release(r < 0 ? r : -2);
    for (i = 0; i < 4096; ++i) {
        r = hc_sd_byte(255);
        if (r != 255)
            break;
    }
    if (r != 0xfe)
        return hc_sd_release(r < 0 || r == 255 ? -1 : -2);
    for (i = 0; i < bytes; ++i) {
        r = hc_sd_byte(255);
        if (r < 0)
            return hc_sd_release(-1);
        buf[i] = (unsigned char)r;
        crc = hc_sd_crc(crc, buf[i]);
    }
    hi = hc_sd_byte(255);
    lo = hc_sd_byte(255);
    if (hi < 0 || lo < 0)
        return hc_sd_release(-1);
    return hc_sd_release(crc == (unsigned int)(hi * 256 + lo) ? 0 : -3);
}

static inline int hc_sd_read(unsigned int lba, unsigned char *buf)
{
    return hc_sd_data(17, lba, buf, 512);
}

/* CSD v2 bits [69:48] count 512 KiB units minus one. A 2 TiB device
 * would wrap a 32-bit block count, so report an error before shifting. */
static inline int hc_sd_capacity(unsigned int *sectors)
{
    unsigned char csd[16];
    unsigned int units;
    int result;
    *sectors = 0;
    result = hc_sd_data(9, 0, csd, sizeof(csd));
    if (result)
        return result;
    if ((csd[0] >> 6) != 1)
        return -4;
    units = 1u + (((unsigned int)(csd[7] & 63u) << 16) |
                  ((unsigned int)csd[8] << 8) | csd[9]);
    if (units > (0xffffffffu >> 10))
        return -4;
    *sectors = units << 10;
    return 0;
}

static inline int hc_sd_write(unsigned int lba, const unsigned char *buf)
{
    unsigned int i, crc = 0;
    int r = hc_sd_command(24, lba);
    if (r)
        return hc_sd_release(r < 0 ? r : -2);
    if (hc_sd_byte(255) < 0 || hc_sd_byte(0xfe) < 0)
        return hc_sd_release(-1);
    for (i = 0; i < 512; ++i) {
        if (hc_sd_byte(buf[i]) < 0)
            return hc_sd_release(-1);
        crc = hc_sd_crc(crc, buf[i]);
    }
    if (hc_sd_byte(crc >> 8) < 0 || hc_sd_byte(crc) < 0)
        return hc_sd_release(-1);
    for (i = 0; i < 10; ++i) {
        r = hc_sd_byte(255);
        if (r != 255)
            break;
    }
    if (r < 0 || r == 255)
        return hc_sd_release(-1);
    if ((r & 31) != 5)
        return hc_sd_release((r & 31) == 11 ? -3 : -2);
    return hc_sd_release(hc_sd_ready());
}

#endif
