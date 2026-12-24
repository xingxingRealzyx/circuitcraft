#pragma once

// External SPI test fixture only. The board sees one MISO level and drives
// MOSI, CS_N and SCK. No connection to registers, internal clocks or buses.
// A file stores complete SDHC-style 512-byte sectors, including any partitions.
// This exercises single-block commands, not a complete flash card controller.

#include <cstdint>
#include <cstdio>
#include <sys/stat.h>

class SDCard {
  public:
    bool miso = true; // externally pulled up, including when no card is mounted

    SDCard() = default;
    SDCard(const SDCard &) = delete;
    SDCard &operator=(const SDCard &) = delete;
    ~SDCard() {
        if (file_)
            std::fclose(file_);
    }

    bool mount(const char *path, bool writable = false) {
        struct stat info {};
        if (file_ || !path || stat(path, &info) || !S_ISREG(info.st_mode) ||
            info.st_size <= 0 || info.st_size % 512 || std::uint64_t(info.st_size / 512) > (1ull << 32))
            return false;
        file_ = std::fopen(path, writable ? "r+b" : "rb");
        if (!file_)
            return false;
        writable_ = writable;
        blocks_ = std::uint64_t(info.st_size / 512);
        return true;
    }

    std::uint64_t blocks() const { return blocks_; }

    void tick(bool cs_n, bool sck, bool mosi) {
        if (!file_)
            return;
        const bool rise = !clock_ && sck;
        const bool fall = clock_ && !sck;
        clock_ = sck;
        if (cs_n) {
            if (rise && mosi && power_clocks_ < 74)
                ++power_clocks_;
            // CS release aborts partial commands and partial data packets.
            bits_ = command_index_ = reply_index_ = reply_size_ = write_count_ = 0;
            writing_ = false;
            miso = true;
            return;
        }
        if (rise) {
            input_ = (input_ << 1) | unsigned(mosi);
            if (++bits_ == 8) {
                bits_ = 0;
                if (reply_index_ == reply_size_) {
                    reply_index_ = reply_size_ = 0;
                    receive(input_);
                }
            }
        }
        if (fall) {
            if (bits_ == 0)
                output_ = reply_index_ < reply_size_ ? reply_[reply_index_++] : 0xff;
            else
                output_ <<= 1;
            miso = output_ & 0x80;
        }
    }

  private:
    std::FILE *file_ = nullptr;
    bool writable_ = false, clock_ = false, spi_ = false, idle_ = true, app_ = false;
    bool writing_ = false, initializing_ = false;
    std::uint64_t blocks_ = 0;
    std::uint32_t lba_ = 0;
    unsigned power_clocks_ = 0, bits_ = 0, command_index_ = 0;
    unsigned reply_index_ = 0, reply_size_ = 0, write_count_ = 0;
    unsigned char input_ = 0, output_ = 0xff, command_[6] {}, payload_[514] {}, reply_[520] {};

    static unsigned crc16(const unsigned char *p, unsigned count) {
        unsigned crc = 0;
        for (unsigned i = 0; i < count; ++i) {
            crc ^= unsigned(p[i]) << 8;
            for (unsigned j = 0; j < 8; ++j)
                crc = ((crc << 1) ^ ((crc & 0x8000) ? 0x1021 : 0)) & 0xffff;
        }
        return crc;
    }

    void push(unsigned value) { reply_[reply_size_++] = static_cast<unsigned char>(value); }

    void send_data(const unsigned char *data, unsigned count) {
        push(0);
        push(0xff);
        push(0xfe);
        for (unsigned i = 0; i < count; ++i)
            push(data[i]);
        const unsigned crc = crc16(data, count);
        push(crc >> 8);
        push(crc);
    }

    void send_csd() {
        // CSD v2 C_SIZE[69:48] represents only complete 512 KiB units.
        // A tiny protocol-test file may not contain even a single unit.
        if (blocks_ < 1024) {
            push(0x40);
            return;
        }
        const auto size = static_cast<std::uint32_t>((blocks_ >> 10) - 1);
        unsigned char csd[16] = {0x40, 0x0e, 0x00, 0x32, 0x5b, 0x59, 0, 0,
                                 0,    0,    0x7f, 0x80, 0x0a, 0x40, 0, 0};
        csd[7] = (size >> 16) & 0x3f;
        csd[8] = (size >> 8) & 255;
        csd[9] = size & 255;
        if (!writable_)
            csd[14] |= 0x10; // temporary write protection
        unsigned crc = 0;
        for (unsigned i = 0; i < 15; ++i)
            for (int bit = 7; bit >= 0; --bit) {
                const bool feedback = ((crc >> 6) ^ (csd[i] >> bit)) & 1;
                crc = ((crc << 1) & 0x7f) ^ (feedback ? 0x09 : 0);
            }
        csd[15] = (crc << 1) | 1;
        send_data(csd, 16);
    }

    void write_byte(unsigned char byte) {
        if (!write_count_) {
            if (byte == 0xfe)
                ++write_count_;
            return;
        }
        payload_[write_count_ - 1] = byte;
        if (++write_count_ != sizeof(payload_) + 1)
            return;
        writing_ = false;
        const unsigned sent_crc = unsigned(payload_[512]) * 256 + payload_[513];
        if (sent_crc != crc16(payload_, 512)) {
            push(0x0b); // CRC reject
        } else if (!writable_ || fseeko(file_, off_t(lba_) * 512, SEEK_SET) ||
                   std::fwrite(payload_, 1, 512, file_) != 512 || std::fflush(file_)) {
            push(0x0d);
        } else {
            push(0x05);
            push(0); // programming busy
            push(0);
        }
    }

    void receive(unsigned char byte) {
        if (writing_) {
            write_byte(byte);
            return;
        }
        if (!command_index_ && (byte & 0xc0) != 0x40)
            return;
        command_[command_index_++] = byte;
        if (command_index_ != 6)
            return;
        command_index_ = 0;
        if (power_clocks_ < 74)
            return;
        const unsigned cmd = command_[0] & 0x3f;
        const bool app = app_;
        app_ = false;
        std::uint32_t arg = 0;
        for (unsigned i = 1; i < 5; ++i)
            arg = (arg << 8) | command_[i];
        if (!spi_ && cmd != 0)
            return;
        push(0xff); // one idle byte before R1
        if (!(byte & 1) || (cmd == 0 && (arg || byte != 0x95)) ||
            (cmd == 8 && (arg != 0x1aa || byte != 0x87))) {
            push(8 | unsigned(idle_));
        } else if (cmd == 0) {
            spi_ = idle_ = true;
            initializing_ = false;
            push(1);
        } else if (cmd == 8) {
            push(idle_);
            push(0);
            push(0);
            push(1);
            push(0xaa);
        } else if (cmd == 55) {
            app_ = true;
            push(idle_);
        } else if (cmd == 41 && app && (arg & 0x40000000)) {
            idle_ = !initializing_;
            initializing_ = true;
            push(idle_);
        } else if (cmd == 58) {
            push(idle_);
            push(idle_ ? 0 : 0xc0); // power-up status + CCS
            push(0xff);
            push(0x80);
            push(0);
        } else if (!idle_ && cmd == 9) {
            send_csd();
        } else if (idle_ || (cmd != 17 && cmd != 24)) {
            push(4 | unsigned(idle_));
        } else if (arg >= blocks_) {
            push(0x20);
        } else if (cmd == 24) {
            if (!writable_) {
                push(0x40);
                return;
            }
            lba_ = arg;
            writing_ = true;
            write_count_ = 0;
            push(0);
        } else if (fseeko(file_, off_t(arg) * 512, SEEK_SET) ||
                   std::fread(payload_, 1, 512, file_) != 512) {
            push(0x20);
        } else {
            send_data(payload_, 512);
        }
    }
};
