#pragma once

#include <cstdint>
#include <cstdio>
#include <string>
#include <string_view>

// External synchronous 8N1 fixture. Only serial pins and the receiver's
// buffer-full indication cross the boundary into the simulated board.
struct Console {
    bool rx = true;
    std::string tx;
    bool passed = false, test_io = false;
    // Timestamp the final received stop bit. These observations never
    // drive a pin or advance guest time.
    std::uint64_t init_message = 0, welcome = 0, login = 0, shell = 0, checked = 0;

    // Sample the settled high phase and prepare RX for the next rising edge.
    void tick(bool level, bool ready, std::uint64_t clock) {
        if (!level || tx_bit_ != 0)
            sample(level, clock);
        if (rx_bits_ || await_accept_ || !input_.empty())
            send(ready);
    }

  private:
    enum class Stage { Boot, Login, Uname, Hardware, Arithmetic, File, Devices, WriteCard, ReadCard, Marker, Shutdown };
    Stage stage_ = Stage::Boot;
    std::string line_;
    std::string_view input_;
    unsigned tx_bit_ = 0, tx_byte_ = 0;
    unsigned rx_bits_ = 0, rx_frame_ = 0;
    bool await_accept_ = false;
    bool kernel_ = false, buildroot_ = false, riscv_ = false, arithmetic_ = false;
    bool isa_ = false, nommu_ = false, total_ = false, file_ = false;
    bool devices_ = false, stored_ = false, read_ = false, unmounted_ = false;
    bool framing_error_ = false;

    void sample(bool level, std::uint64_t clock) {
        if (tx_bit_ == 0) {
            // A low level while idle is the start bit.
            tx_byte_ = 0;
            tx_bit_ = 1;
        } else if (tx_bit_ <= 8) {
            tx_byte_ |= unsigned(level) << (tx_bit_ - 1);
            ++tx_bit_;
        } else {
            tx_bit_ = 0;
            if (!level) {
                framing_error_ = true;
                passed = false;
                return;
            }
            const char byte = static_cast<char>(tx_byte_);
            tx.push_back(byte);
            std::fputc(static_cast<int>(tx_byte_), stdout);
            std::fflush(stdout);
            observe(byte, clock);
        }
    }

    void observe(char byte, std::uint64_t clock) {
        // Preserve every byte in tx. Normalize CRLF only for matching.
        if (byte == '\r')
            return;
        if (byte == '\n') {
            if (stage_ == Stage::Boot) {
                if (!init_message && line_.find("Run /init as init process") != std::string::npos)
                    init_message = clock;
                kernel_ |= line_.find("Linux version ") != std::string::npos;
                if (line_.find("Welcome to Buildroot") != std::string::npos && !buildroot_) {
                    buildroot_ = true;
                    welcome = clock;
                }
            } else if (stage_ == Stage::Uname) {
                // The kernel compiler banner can also contain "riscv32".
                riscv_ |= line_.find("riscv32") != std::string::npos;
            } else if (stage_ == Stage::Hardware) {
                isa_ |= line_.find("rv32ima") != std::string::npos;
                nommu_ |= line_.find("mmu") == 0 && line_.find("none") != std::string::npos;
                total_ |= line_.find("MemTotal:") == 0 && line_.find("kB") != std::string::npos;
            } else if (stage_ == Stage::File) {
                file_ |= line_ == "HC32";
            } else if (stage_ == Stage::Arithmetic) {
                arithmetic_ |= line_ == "2368";
            } else if (stage_ == Stage::Devices) {
                devices_ |= line_ == "DEVICES_OK";
            } else if (stage_ == Stage::WriteCard) {
                stored_ |= line_ == "WROTE_SD";
            } else if (stage_ == Stage::ReadCard) {
                read_ |= line_ == "TTL32SD";
                unmounted_ |= line_ == "UNMOUNTED";
            } else if (stage_ == Stage::Marker && line_ == "TTL32_LINUX_OK") {
                passed = kernel_ && buildroot_ && riscv_ && arithmetic_ && isa_ && nommu_ && total_ &&
                         file_ && !framing_error_ &&
                         (!test_io || (devices_ && stored_ && read_ && unmounted_));
                if (passed)
                    checked = clock;
            }
            line_.clear();
            return;
        }
        line_.push_back(byte);
        if (!input_.empty())
            return;
        // These are bytes to send to the guest. No host shell is involved.
        if (stage_ == Stage::Boot && line_ == "buildroot login: ") {
            login = clock;
            input_ = "root\n";
            stage_ = Stage::Login;
        } else if (line_ == "~ # ") {
            switch (stage_) {
            case Stage::Login:
                shell = clock;
                input_ = "uname -a\n";
                stage_ = Stage::Uname;
                break;
            case Stage::Uname:
                input_ = "cat /proc/cpuinfo; head -n 3 /proc/meminfo\n";
                stage_ = Stage::Hardware;
                break;
            case Stage::Hardware:
                input_ = "echo $((74*32))\n";
                stage_ = Stage::Arithmetic;
                break;
            case Stage::Arithmetic:
                input_ = "echo HC32 > /tmp/bus; cat /tmp/bus\n";
                stage_ = Stage::File;
                break;
            case Stage::File:
                if (test_io) {
                    input_ = "[ -c /dev/gpiochip0 ] && [ -c /dev/fb0 ] && [ -c /dev/i2c-0 ] && "
                             "[ -c /dev/input/event0 ] && echo DEVICES_OK\n";
                    stage_ = Stage::Devices;
                    break;
                }
                [[fallthrough]];
            case Stage::ReadCard:
                input_ = "echo TTL32_LINUX_OK\n";
                stage_ = Stage::Marker;
                break;
            case Stage::Devices:
                input_ = "mount -t vfat /dev/ttlsd /mnt && echo TTL32SD >/mnt/CARD.TXT && "
                         "umount /mnt && echo WROTE_SD\n";
                stage_ = Stage::WriteCard;
                break;
            case Stage::WriteCard:
                input_ = "mount -t vfat /dev/ttlsd /mnt && cat /mnt/CARD.TXT && "
                         "umount /mnt && echo UNMOUNTED\n";
                stage_ = Stage::ReadCard;
                break;
            case Stage::Marker:
                input_ = "poweroff -f\n";
                stage_ = Stage::Shutdown;
                break;
            default:
                break;
            }
        }
    }

    void send(bool ready) {
        if (await_accept_) {
            // A low ready before the stop bit was sampled is not an ACK.
            if (ready)
                await_accept_ = false;
            return;
        }
        if (!rx_bits_) {
            // The previous byte must have been read before another start.
            if (ready)
                return;
            const auto byte = static_cast<unsigned char>(input_.front());
            input_.remove_prefix(1);
            rx_frame_ = (1u << 9) | (unsigned(byte) << 1);
            rx_bits_ = 10;
        }
        rx = (rx_frame_ & 1u) != 0;
        rx_frame_ >>= 1;
        if (--rx_bits_ == 0)
            await_accept_ = true;
    }
};
