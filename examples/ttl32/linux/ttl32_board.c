// SPDX-License-Identifier: GPL-2.0-only
/* Directly wired, fixed-address TTL32 RV32 no-MMU board. */
#include <linux/bio.h>
#include <linux/blkdev.h>
#include <linux/fb.h>
#include <linux/gpio/driver.h>
#include <linux/highmem.h>
#include <linux/init.h>
#include <linux/io.h>
#include <linux/module.h>
#include <linux/mutex.h>
#include <linux/workqueue.h>

#define GPIO_PORT ((void __iomem *)0x12000000)
#define GPIO_VALUE (GPIO_PORT + 4)
#define GPIO_DIR (GPIO_PORT + 8)
#define SPI_PORT ((void __iomem *)0x12000100)
#define HC_SD_IN(off) readl(SPI_PORT + (off))
#define HC_SD_OUT(off, value) writel((value), SPI_PORT + (off))
#include "hc_sd.h"

static DEFINE_RAW_SPINLOCK(gpio_lock);

static void update_bit(void __iomem *addr, unsigned int n, int level)
{
	u32 value = readl(addr);

	writel(level ? value | BIT(n) : value & ~BIT(n), addr);
}

static int ttl_get(struct gpio_chip *chip, unsigned int n)
{
	return !!(readl(GPIO_PORT) & BIT(n));
}

static int ttl_dir(struct gpio_chip *chip, unsigned int n)
{
	return !(readl(GPIO_DIR) & BIT(n));
}

static void ttl_set(struct gpio_chip *chip, unsigned int n, int level)
{
	unsigned long flags;

	raw_spin_lock_irqsave(&gpio_lock, flags);
	update_bit(GPIO_VALUE, n, level);
	raw_spin_unlock_irqrestore(&gpio_lock, flags);
}

static int ttl_input(struct gpio_chip *chip, unsigned int n)
{
	unsigned long flags;

	raw_spin_lock_irqsave(&gpio_lock, flags);
	update_bit(GPIO_DIR, n, 0);
	raw_spin_unlock_irqrestore(&gpio_lock, flags);
	return 0;
}

static int ttl_output(struct gpio_chip *chip, unsigned int n, int level)
{
	unsigned long flags;

	raw_spin_lock_irqsave(&gpio_lock, flags);
	/* Set the data latch before enabling this pin's driver. */
	update_bit(GPIO_VALUE, n, level);
	update_bit(GPIO_DIR, n, 1);
	raw_spin_unlock_irqrestore(&gpio_lock, flags);
	return 0;
}

static struct gpio_chip ttl_gpio = {
	.label = "ttl32", .owner = THIS_MODULE, .base = 0, .ngpio = 32,
	.get = ttl_get, .set = ttl_set, .get_direction = ttl_dir,
	.direction_input = ttl_input, .direction_output = ttl_output,
};

static int __init ttl_gpio_init(void)
{
	return gpiochip_add_data(&ttl_gpio, NULL);
}
device_initcall(ttl_gpio_init);

/* One byte per logical pixel, B/G/R in bits 0/1/2. The video board
 * exposes a write port only. Reads are from the software shadow.
 */
#define VIDEO ((void __iomem *)0x12000400)
#define WIDTH 80
#define HEIGHT 60
static u8 pixels[WIDTH * HEIGHT];
static DEFINE_MUTEX(video_lock);

static void refresh(unsigned int first, unsigned int end)
{
	unsigned int n;

	writel(0, VIDEO + 8);
	for (n = first; n < end; n++) {
		u32 packet = ((pixels[n] & 7) << 13) | ((n / WIDTH) << 7) | (n % WIDTH);

		writel(packet, VIDEO);
		writel(1, VIDEO + 4);
	}
	writel(1, VIDEO + 8);
}

static ssize_t video_read(struct fb_info *info, char __user *buf, size_t count, loff_t *pos)
{
	ssize_t ret;

	mutex_lock(&video_lock);
	ret = simple_read_from_buffer(buf, count, pos, pixels, sizeof(pixels));
	mutex_unlock(&video_lock);
	return ret;
}

static ssize_t video_write(struct fb_info *info, const char __user *buf, size_t count, loff_t *pos)
{
	loff_t start = *pos;
	ssize_t n;

	mutex_lock(&video_lock);
	n = simple_write_to_buffer(pixels, sizeof(pixels), pos, buf, count);
	if (n > 0)
		refresh(start, start + n);
	mutex_unlock(&video_lock);
	return n;
}

static int video_no_mmap(struct fb_info *info, struct vm_area_struct *area)
{
	return -ENODEV;
}

static const struct fb_ops video_ops = {
	.owner = THIS_MODULE, .fb_read = video_read, .fb_write = video_write,
	.fb_mmap = video_no_mmap,
};

static int __init ttl_video_init(void)
{
	struct fb_info *fb = framebuffer_alloc(0, NULL);
	unsigned int x, y;
	int ret;

	if (!fb)
		return -ENOMEM;
	fb->fbops = &video_ops;
	fb->screen_buffer = pixels;
	fb->screen_size = sizeof(pixels);
	fb->fix = (struct fb_fix_screeninfo) {
		.id = "ttl32-vga", .type = FB_TYPE_PACKED_PIXELS,
		.visual = FB_VISUAL_TRUECOLOR, .line_length = WIDTH, .smem_len = sizeof(pixels),
	};
	fb->var = (struct fb_var_screeninfo) {
		.xres = WIDTH, .yres = HEIGHT, .xres_virtual = WIDTH, .yres_virtual = HEIGHT,
		.bits_per_pixel = 8, .red = {2, 1, 0}, .green = {1, 1, 0}, .blue = {0, 1, 0},
	};
	/* Color bars, black/white reference and single-pixel checkerboard.
	 * Initialize every SRAM location before the first visible scan. */
	for (y = 0; y < HEIGHT; y++)
		for (x = 0; x < WIDTH; x++)
			pixels[y * WIDTH + x] = y < 42 ? 7 - x / 10 :
				y < 50 ? (x < WIDTH / 2 ? 0 : 7) : ((x ^ y) & 1) * 7;
	refresh(0, sizeof(pixels));
	ret = register_framebuffer(fb);
	if (ret)
		framebuffer_release(fb);
	return ret;
}
device_initcall(ttl_video_init);

/* One card, no hotplug. All operations run in order in process context.
 * CMD24 completes only after the card has left its programming-busy state.
 */
struct ttl_io {
	struct work_struct work;
	struct bio *bio;
};
static struct workqueue_struct *sd_queue;

static void sd_transfer(struct work_struct *work)
{
	struct ttl_io *io = container_of(work, struct ttl_io, work);
	struct bio *bio = io->bio;
	sector_t sector = bio->bi_iter.bi_sector;
	struct bvec_iter iter;
	struct bio_vec bvec;
	int rc = 0;

	if (bio_op(bio) == REQ_OP_FLUSH)
		goto done;
	if (bio_op(bio) != REQ_OP_WRITE && bio_op(bio) != REQ_OP_READ) {
		bio->bi_status = BLK_STS_NOTSUPP;
		goto done;
	}
	bio_for_each_segment(bvec, bio, iter) {
		unsigned int offset;
		u8 *ptr;

		if (bvec.bv_len % 512) {
			rc = -EINVAL;
			break;
		}
		ptr = bvec_kmap_local(&bvec);
		for (offset = 0; offset < bvec.bv_len; offset += 512) {
			if (bio_op(bio) == REQ_OP_WRITE)
				rc = hc_sd_write(sector, ptr + offset);
			else
				rc = hc_sd_read(sector, ptr + offset);
			if (rc)
				break;
			sector++;
		}
		kunmap_local(ptr);
		if (rc)
			break;
		cond_resched();
	}
	if (rc)
		bio->bi_status = BLK_STS_IOERR;
done:
	kfree(io);
	bio_endio(bio);
}

static void sd_submit(struct bio *bio)
{
	struct ttl_io *io = kmalloc(sizeof(*io), GFP_ATOMIC);

	if (!io) {
		bio_io_error(bio);
		return;
	}
	io->bio = bio;
	INIT_WORK(&io->work, sd_transfer);
	queue_work(sd_queue, &io->work);
}

static const struct block_device_operations sd_ops = {
	.owner = THIS_MODULE, .submit_bio = sd_submit,
};

static int __init ttl_sd_init(void)
{
	unsigned int sectors;
	struct gendisk *disk;
	int major, rc;

	if (hc_sd_init() || hc_sd_capacity(&sectors)) {
		pr_info("ttl32: no compatible SPI card at boot\n");
		return 0;
	}
	major = register_blkdev(0, "ttlsd");
	if (major < 0)
		return major;
	sd_queue = alloc_ordered_workqueue("ttlsd", WQ_MEM_RECLAIM);
	if (!sd_queue) {
		rc = -ENOMEM;
		goto unregister;
	}
	disk = blk_alloc_disk(NUMA_NO_NODE);
	if (!disk) {
		rc = -ENOMEM;
		goto destroy;
	}
	disk->major = major;
	disk->first_minor = 0;
	disk->minors = 16;
	disk->fops = &sd_ops;
	strscpy(disk->disk_name, "ttlsd", DISK_NAME_LEN);
	blk_queue_logical_block_size(disk->queue, 512);
	blk_queue_max_hw_sectors(disk->queue, 8);
	set_capacity(disk, sectors);
	rc = add_disk(disk);
	if (!rc) {
		pr_info("ttl32: SPI card, %u sectors\n", sectors);
		return 0;
	}
	put_disk(disk);
destroy:
	destroy_workqueue(sd_queue);
unregister:
	unregister_blkdev(major, "ttlsd");
	return rc;
}
device_initcall(ttl_sd_init);
