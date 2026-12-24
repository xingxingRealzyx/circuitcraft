// Compiled pin graph runner. Boot payload comes only from eight NOR chips.
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <chrono>
#include <string>
#include "hc_console.hpp"
#include "hc_sd_card.hpp"

static uint64_t clocks, retired, transfers, traps, writes, interrupts, prefetches, discarded;
static uint64_t first_irq, previous_irq, irq_gap, same_irq_run, longest_run;
static uint32_t previous_irq_pc;
// Passive observation only. Count complete trap-to-MRET windows, including
// nested handlers. Never modify the controller, CLINT or guest clock.
static uint64_t irq_start, irq_depth, irq_cycles, irq_returns, irq_retired, irq_longest;
static uint64_t irq_first_retired, irq_start_retired;
static uint32_t last_normal_pc;
static uint32_t last_pc, last_ir, last_cause, last_bad;
static bool ended, poweroff;
static Console uart;
static FILE *trace, *timer_trace;
static unsigned timer_events;
// Passive bus probe. Keep enough samples to diagnose repeated IRQ returns.
static void timer_event(const char *event, uint32_t address, uint32_t data) {
    if (timer_events < 256) {
        fprintf(timer_trace, "%llu,%s,0x%08x,%u\n", (unsigned long long)clocks, event, address, data);
        ++timer_events;
    }
}
static uint32_t reglog[32];
static uint64_t trace_limit = 512;
static bool started;
static uint64_t boot_writes, first_fetch, unknown_bytes;
static uint32_t arg0, arg1;
static uint8_t valid[128][1 << 16];
static auto begin = std::chrono::steady_clock::now();
static void status(const char *reason) {
    double t = std::chrono::duration<double>(std::chrono::steady_clock::now() - begin).count();
    fprintf(stderr,
            "%s %.2f s  clocks=%llu retired=%llu bus=%llu writes=%llu traps=%llu irq=%llu pc=%08x "
            "ir=%08x cause=%08x tval=%08x tx=%zu\n",
            reason, t, (unsigned long long)clocks, (unsigned long long)retired,
            (unsigned long long)transfers, (unsigned long long)writes, (unsigned long long)traps,
            (unsigned long long)interrupts, last_pc, last_ir, last_cause, last_bad, uart.tx.size());
    fflush(stderr);
}
[[noreturn]] static void fail(const char *reason) {
    status(reason);
    std::exit(2);
}

template <size_t N> struct Packages {
    uint8_t bytes[N][1 << 19];
    uint32_t get(unsigned part, unsigned addr) const {
        if constexpr (N == 128) {
            if (!(valid[part][addr >> 3] & (1u << (addr & 7))))
                ++unknown_bytes;
        }
        return bytes[part][addr];
    }
    void set(unsigned part, unsigned addr, unsigned value) {
        ++writes;
        valid[part][addr >> 3] |= uint8_t(1u << (addr & 7));
        bytes[part][addr] = uint8_t(value);
    }
};
static Packages<128> sram;
static Packages<8> flash;
static void dump_ram() {
    boot_writes = writes;
    first_fetch = clocks;
    arg0 = reglog[10];
    arg1 = reglog[11];
    FILE *f = fopen("handoff.raw", "wb");
    if (!f || fwrite(&sram, 1, sizeof(sram), f) != sizeof(sram))
        fail("cannot record SRAM");
    fclose(f);
    f = fopen("valid.raw", "wb");
    if (!f || fwrite(valid, 1, sizeof(valid), f) != sizeof(valid))
        fail("cannot record SRAM validity");
    fclose(f);
    status("CPU first fetch");
}

static void observe(uint32_t address, unsigned lanes, uint32_t data, bool fetch, bool write) {
    if (!lanes)
        return;
    if (!started) {
        started = true;
        dump_ram();
    }
    if ((address & ~7u) == 0x11004000u || (address & ~7u) == 0x1100bff8u)
        timer_event(write ? "write" : "read", address, data);
    if (++transfers <= trace_limit) {
        fprintf(trace, "%u,%u,%u,%u,%u\n", address, lanes, data, fetch, write);
        if (transfers == trace_limit)
            fflush(trace);
    }
}
static void trap(uint32_t pc, uint32_t ir, uint32_t cause, uint32_t value) {
    ++traps;
    last_pc = pc;
    last_ir = ir;
    last_cause = cause;
    last_bad = value;
    if (irq_depth)
        ++irq_depth;
    else if (cause == 0x80000007u) {
        irq_depth = 1;
        irq_start = clocks;
        irq_start_retired = retired;
        if (!first_irq)
            irq_first_retired = retired;
    }
    if (cause == 0x80000007u) {
        timer_event("irq", pc, ir);
        if (previous_irq == 0)
            first_irq = clocks;
        else
            irq_gap = clocks - previous_irq;
        same_irq_run = previous_irq && pc == previous_irq_pc ? same_irq_run + 1 : 1;
        if (same_irq_run > longest_run)
            longest_run = same_irq_run;
        previous_irq = clocks;
        previous_irq_pc = pc;
    }
    interrupts += cause >> 31;
    if (traps <= 5 || (traps & 0xfffff) == 0)
        status("trap");
}
static void retire(uint32_t pc, uint32_t ir) {
    ++retired;
    if (!irq_depth)
        last_normal_pc = pc;
    else if (ir == 0x30200073u && --irq_depth == 0) {
        const auto duration = clocks + 1 - irq_start;
        irq_cycles += duration;
        irq_retired += retired - irq_start_retired;
        ++irq_returns;
        if (duration > irq_longest)
            irq_longest = duration;
    }
    last_pc = pc;
    last_ir = ir;
    if (retired == 1 || retired == 397 || retired % 1000000 == 0)
        status("running");
}
static void log_wb(unsigned index, uint32_t value) {
    if (index)
        reglog[index] = value;
}
static void stop(bool off, bool reboot) {
    if (off == reboot)
        fail("bad power latch");
    ended = true;
    poweroff = off;
}

// Only these external pins and the storage backing file enter the fixtures.
// Clock and data are released high with no keyboard attached.
static SDCard sd_card;
static struct Keyboard {
    bool clk = true, data = true;
    std::string bytes;
    uint64_t half = 0, start = 0;

    void advance(uint64_t t) {
        if (!half || !started || t < first_fetch + start)
            return;
        const auto phase = (t - first_fetch - start) / half;
        const auto index = phase / 26; // 11 frame bits, then two idle bits
        const auto bit = phase % 26 / 2;
        if (index >= bytes.size() || bit >= 11) {
            clk = data = true;
            if (index >= bytes.size())
                half = 0;
            return;
        }
        const auto b = static_cast<uint8_t>(bytes[index]);
        clk = !(phase & 1);
        data = bit == 10 || (bit == 9 ? !__builtin_parity(b)
                                      : bit && ((b >> (bit - 1)) & 1));
    }
} keyboard;
static FILE *video;
static bool video_enabled;
static void pixel_write(unsigned packet) {
    fprintf(video, "%llu,%u\n", (unsigned long long)clocks, packet);
}
static void pixel_enable(bool level) {
    if (level != video_enabled) {
        pixel_write(65536 + level);
        video_enabled = level;
        fflush(video);
    }
}

// Passive snapshots of the settled high phase. Skip power-on and the first
// instruction (the operand latches have no reset). Each phase takes a short
// prefix, then one sample after each newly observed console milestone.
static struct LedProbe {
    unsigned count = 0, milestone = 0;
    bool due(unsigned prefix) {
        if (!retired)
            return false;
        const unsigned now = uart.checked ? 4 : uart.shell ? 3 : uart.login ? 2 : uart.init_message ? 1 : 0;
        if (count >= prefix && milestone == now)
            return false;
        ++count;
        milestone = now;
        return true;
    }
} led_bus, led_operands, led_writeback;

static FILE *led_trace;
template <size_t N> static void capture_leds(const char *phase, const uint32_t (&pins)[N]) {
    if (!led_trace)
        led_trace = fopen("leds.csv", "a");
    if (!led_trace)
        fail("LED trace");
    fprintf(led_trace, "%llu,%s", (unsigned long long)clocks, phase);
    for (uint32_t word : pins)
        fprintf(led_trace, ",%08x", word);
    fputc('\n', led_trace);
    if (fflush(led_trace) || ferror(led_trace))
        fail("LED trace write");
}

#include "graph.inc"

int main(int argc, char **argv) {
    if (argc < 2)
        return 2;
    uint64_t limit = std::stoull(argv[1]);
    if (argc >= 3)
        trace_limit = std::stoull(argv[2]);
    FILE *f = fopen("flash.raw", "rb");
    if (!f || fread(&flash, 1, sizeof(flash), f) != sizeof(flash) || getc(f) != EOF)
        fail("flash input");
    fclose(f);
    trace = fopen("trace.csv", "w");
    if (!trace)
        fail("trace");
    timer_trace = fopen("timer.csv", "w");
    if (!timer_trace)
        fail("timer trace");
    fprintf(timer_trace, "clock,event,address_or_pc,data_or_ir\n");
    if (argc >= 4 && std::string(argv[3]) == "io") {
        video = fopen("video.csv", "w");
        if (!video)
            fail("video trace");
        fprintf(video, "clock,packet\n0,65536\n");
        if (argc >= 5 && std::string(argv[4]) == "card" && !sd_card.mount("sd.raw", true))
            fail("SD image");
        uart.test_io = argc >= 6 && std::string(argv[5]) == "check";
        if (argc >= 8) {
            keyboard.half = std::stoull(argv[6]);
            keyboard.start = std::stoull(argv[7]);
            f = fopen("ps2.raw", "rb");
            if (!f || !keyboard.half)
                fail("keyboard input");
            for (int b; (b = fgetc(f)) != EOF;)
                keyboard.bytes.push_back(static_cast<char>(b));
            fclose(f);
        }
    }
    reset_pins();
    uint64_t shell_irq_cycles = 0;
    while (!ended && clocks <= limit) {
        step();
        if (uart.shell && uart.shell == clocks)
            shell_irq_cycles = irq_cycles + (irq_depth ? clocks + 1 - irq_start : 0);
        ++clocks;
        if ((clocks & 0xffffff) == 0)
            status("progress");
    }
    if (video)
        fclose(video);
    if (led_trace)
        fclose(led_trace);
    fclose(timer_trace);
    fclose(trace);
    status(!ended ? "limit" : poweroff ? "poweroff" : "reboot");
    f = fopen("native.json", "w");
    if (!f)
        fail("report");
    fprintf(f,
            "{\"clocks\":%llu,\"retired\":%llu,\"transfers\":%llu,\"traps\":%llu,\"irq\":%llu,"
            "\"writes\":%llu,\"pc\":%u,\"halt\":\"%s\",\"serial_check\":%s,\"registers\":[",
            (unsigned long long)clocks - 1, (unsigned long long)retired, (unsigned long long)transfers,
            (unsigned long long)traps, (unsigned long long)interrupts, (unsigned long long)writes,
            last_pc,
            !ended     ? "timeout"
            : poweroff ? "poweroff"
                       : "reboot",
            uart.passed ? "true" : "false");
    for (unsigned i = 0; i < 32; ++i)
        fprintf(f, "%s%u", i ? "," : "", reglog[i]);
    fprintf(f, "],\"irq_windows\":{\"complete\":%llu,\"clocks\":%llu,\"retired\":%llu,"
               "\"longest\":%llu,\"open_clocks\":%llu,\"open_retired\":%llu,"
               "\"first_retired\":%llu,\"last_outside_pc\":%u},",
            (unsigned long long)irq_returns, (unsigned long long)irq_cycles,
            (unsigned long long)irq_retired, (unsigned long long)irq_longest,
            (unsigned long long)(irq_depth ? clocks - irq_start : 0),
            (unsigned long long)(irq_depth ? retired - irq_start_retired : 0),
            (unsigned long long)irq_first_retired, last_normal_pc);
    if (uart.init_message)
        fprintf(f, "\"boot_observations\":{\"init_message\":%llu,\"irq_clocks_at_shell\":%llu},",
                (unsigned long long)uart.init_message, (unsigned long long)shell_irq_cycles);
    fprintf(f, "\"uart_clocks\":{\"welcome\":%llu,\"login\":%llu,\"shell\":%llu,\"checked\":%llu},",
            (unsigned long long)uart.welcome, (unsigned long long)uart.login,
            (unsigned long long)uart.shell, (unsigned long long)uart.checked);
    fprintf(f,
            "\"a0\":%u,\"a1\":%u,\"boot_writes\":%llu,\"first_fetch_clock\":%llu,\"unwritten_reads\":"
            "%llu,\"first_timer_irq\":%llu,\"last_timer_irq_pc\":%u,\"last_timer_irq_gap\":%llu,"
            "\"max_same_timer_pc_run\":%llu,\"prefetches\":%llu,\"discarded_prefetches\":%llu}\n",
            arg0, arg1, (unsigned long long)boot_writes, (unsigned long long)first_fetch,
            (unsigned long long)unknown_bytes, (unsigned long long)first_irq, previous_irq_pc,
            (unsigned long long)irq_gap, (unsigned long long)longest_run, (unsigned long long)prefetches, (unsigned long long)discarded);
    fclose(f);
    return ended && poweroff ? 0 : 1;
}
