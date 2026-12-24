// SPDX-License-Identifier: GPL-3.0-only
// Single-process /init for the pinned Buildroot RV32 no-MMU initramfs.
// No libc, GOT or writable globals. BusyBox still owns PID 1 after execve.
enum {
    DUP3 = 24, MKDIRAT = 34, SYMLINKAT = 36, MOUNT = 40, OPENAT = 56,
    CLOSE = 57, WRITE = 64, EXIT = 93, SETHOSTNAME = 161, EXECVE = 221,
    AT_FDCWD = -100, O_RDWR = 2, MS_NOSUID = 2, MS_NODEV = 4, EEXIST = 17
};

// Linux/RISC-V bFLT stack starts with argc, argv[], NULL, envp[].
__asm__(".section .text.entry,\"ax\"\n"
        ".globl _start\n"
        "_start: mv a0,sp\n"
        "andi sp,sp,-16\n"
        "tail setup\n"
        ".previous\n");

static inline long call(long nr, long x, long y, long z, long flags, long data)
{
    register long a0 __asm__("a0") = x;
    register long a1 __asm__("a1") = y;
    register long a2 __asm__("a2") = z;
    register long a3 __asm__("a3") = flags;
    register long a4 __asm__("a4") = data;
    register long a7 __asm__("a7") = nr;
    __asm__ volatile("ecall" : "+r"(a0) : "r"(a1), "r"(a2), "r"(a3),
                     "r"(a4), "r"(a7) : "memory");
    return a0;
}

static void check(long result, const char *path)
{
    if (result < 0) {
        // Never continue to a login with a partially initialized filesystem.
        static const char msg[] = "init failed: ";
        long n = 0;
        while (path[n])
            n++;
        call(WRITE, 2, (long)msg, sizeof(msg) - 1, 0, 0);
        call(WRITE, 2, (long)path, n, 0, 0);
        call(WRITE, 2, (long)"\n", 1, 0, 0);
        call(EXIT, 1, 0, 0, 0, 0);
        __builtin_unreachable();
    }
}

static void mountfs(const char *type, const char *dir, long flags, const char *options)
{
    check(call(MOUNT, (long)type, (long)dir, (long)type, flags, (long)options), dir);
}

static void mkdirp(const char *dir)
{
    long ret = call(MKDIRAT, AT_FDCWD, (long)dir, 0755, 0, 0);
    if (ret != -EEXIST)
        check(ret, dir);
}

static void linkfd(const char *target, const char *link)
{
    check(call(SYMLINKAT, (long)target, AT_FDCWD, (long)link, 0, 0), link);
}

void setup(long *stack)
{
    const char *console = "/dev/console";
    mountfs("devtmpfs", "/dev", 0, 0);
    long fd = call(OPENAT, AT_FDCWD, (long)console, O_RDWR, 0, 0);
    check(fd, console);
    for (long i = 0; i < 3; i++)
        if (fd != i)
            check(call(DUP3, fd, i, 0, 0, 0), console);
    if (fd > 2)
        check(call(CLOSE, fd, 0, 0, 0, 0), console);

    // The kernel's initramfs root is already writable. /dev and /run
    // hide their CPIO contents, so create their children after mounting.
    mountfs("proc", "/proc", 0, 0);
    mkdirp("/dev/pts");
    mkdirp("/dev/shm");
    mountfs("devpts", "/dev/pts", 0, "gid=5,mode=620,ptmxmode=0666");
    mountfs("tmpfs", "/dev/shm", 0, "mode=0777");
    mountfs("tmpfs", "/tmp", 0, "mode=1777");
    mountfs("tmpfs", "/run", MS_NOSUID | MS_NODEV, "mode=0755");
    mountfs("sysfs", "/sys", 0, 0);
    mkdirp("/run/lock");
    mkdirp("/run/lock/subsys");
    linkfd("/proc/self/fd", "/dev/fd");
    linkfd("/proc/self/fd/0", "/dev/stdin");
    linkfd("/proc/self/fd/1", "/dev/stdout");
    linkfd("/proc/self/fd/2", "/dev/stderr");
    check(call(SETHOSTNAME, (long)HOSTNAME, sizeof(HOSTNAME) - 1, 0, 0, 0), "/etc/hostname");

    const char *init = "/sbin/init";
    stack[1] = (long)init;
    check(call(EXECVE, (long)init, (long)(stack + 1), (long)(stack + 2 + stack[0]), 0, 0), init);
}
