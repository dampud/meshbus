// SX1261 on the WM1303 module (/dev/spidev0.1, reset GPIO5) as a RECEIVE-ONLY wM-Bus T1/C1 receiver.
// Output: UDP 127.0.0.1:9520, one line per frame: "unix_ms;0;sx1261;rssi;0;size;HEX".
// No BUSY/DIO lines are routed to the host on this board (Semtech HAL waits 1 ms instead) -> all polled.
//
// HARD RULE: this program never transmits. tx_guard() aborts on any TX-related opcode.
//
// Modes:
//   fixed : fixed 255-byte packets after sync (step 3: RF path / RSSI check)
//   probe : like fixed, but logs RX write pointer (reg 0x0803) during reception
//   long  : stretch packets beyond 255 B by moving the payload-length register (0x06BB) ahead of the
//           write pointer and reading the 256-byte RX buffer as a ring (step 4)
#define _GNU_SOURCE
#include <arpa/inet.h>
#include <errno.h>
#include <fcntl.h>
#include <gpiod.h>
#include <linux/spi/spidev.h>
#include <netinet/in.h>
#include <sched.h>
#include <signal.h>
#include <stdarg.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/ioctl.h>
#include <sys/socket.h>
#include <time.h>
#include <unistd.h>

#define SPI_DEV "/dev/spidev0.1"
#define SPI_HZ 2000000
#define RESET_GPIO 5
#define FREQ_HZ_DEFAULT 868950000UL
#define UDP_PORT 9520

// SX126x opcodes
enum {
    OP_SET_STANDBY = 0x80, OP_SET_RX = 0x82, OP_SET_TX = 0x83, OP_SET_RF_FREQ = 0x86, OP_SET_PKT_TYPE = 0x8A,
    OP_SET_MOD_PARAMS = 0x8B, OP_SET_PKT_PARAMS = 0x8C, OP_SET_TX_PARAMS = 0x8E, OP_SET_BUF_BASE = 0x8F,
    OP_SET_PA_CONFIG = 0x95, OP_CALIB_IMAGE = 0x98, OP_STOP_TIMER_PREAMBLE = 0x9F, OP_SET_DIO_IRQ = 0x08,
    OP_CLR_IRQ = 0x02, OP_CLR_DEV_ERR = 0x07, OP_WRITE_REG = 0x0D, OP_READ_REG = 0x1D, OP_READ_BUF = 0x1E,
    OP_GET_IRQ = 0x12, OP_GET_RXBUF = 0x13, OP_GET_PKT_STATUS = 0x14, OP_GET_DEV_ERR = 0x17, OP_GET_STATUS = 0xC0,
    OP_SET_TX_CW = 0xD1, OP_SET_TX_INF_PREAMBLE = 0xD2,
};
enum { IRQ_RX_DONE = 1 << 1, IRQ_PREAMBLE = 1 << 2, IRQ_SYNC = 1 << 3, IRQ_TIMEOUT = 1 << 9, IRQ_ALL = 0x03FF };
#define REG_RX_PTR 0x0803
#define REG_PLD_LEN 0x06BB
#define REG_SYNC 0x06C0
#define REG_RXGAIN 0x08AC

static int spi = -1, udp = -1;
static const char *mode = "fixed";
static volatile sig_atomic_t stop_flag = 0;
static unsigned long st_pkts, st_long, st_bytes, st_reinit, st_overrun, st_timeouts, st_falsesync;
#define TAIL_MARGIN 4

static void logf_(const char *fmt, ...)
{
    va_list ap;
    va_start(ap, fmt);
    vfprintf(stderr, fmt, ap);
    va_end(ap);
    fputc('\n', stderr);
}

static uint64_t now_us(void)
{
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000ULL + ts.tv_nsec / 1000;
}
static void sleep_us(unsigned us)
{
    struct timespec ts = {us / 1000000, (us % 1000000) * 1000};
    while (nanosleep(&ts, &ts) && errno == EINTR) {
    }
}

static void tx_guard(uint8_t op)
{
    if (op == OP_SET_TX || op == OP_SET_TX_CW || op == OP_SET_TX_INF_PREAMBLE || op == OP_SET_PA_CONFIG ||
        op == OP_SET_TX_PARAMS) {
        logf_("FATAL: TX opcode 0x%02X blocked (receive-only build)", op);
        abort();
    }
}

// One SPI transaction. No BUSY pin: wait `pre_us` before talking to the chip (HAL uses 1000 us).
static int xfer(const uint8_t *tx, uint8_t *rx, size_t n, unsigned pre_us)
{
    tx_guard(tx[0]);
    if (pre_us) sleep_us(pre_us);
    struct spi_ioc_transfer t = {0};
    t.tx_buf = (uintptr_t)tx;
    t.rx_buf = (uintptr_t)rx;
    t.len = n;
    t.speed_hz = SPI_HZ;
    t.bits_per_word = 8;
    return ioctl(spi, SPI_IOC_MESSAGE(1), &t) < 0 ? -1 : 0;
}
static int cmd(uint8_t op, const uint8_t *args, size_t n, unsigned pre_us)
{
    uint8_t tx[64] = {op}, rx[64];
    memcpy(tx + 1, args, n);
    return xfer(tx, rx, n + 1, pre_us);
}
static int cmd_read(uint8_t op, uint8_t *out, size_t n, unsigned pre_us) // op, NOP(status), data...
{
    uint8_t tx[300] = {op}, rx[300];
    if (xfer(tx, rx, n + 2, pre_us)) return -1;
    memcpy(out, rx + 2, n);
    return rx[1];
}
static int reg_w(uint16_t a, const uint8_t *d, size_t n, unsigned pre_us)
{
    uint8_t args[40] = {a >> 8, a & 0xFF};
    memcpy(args + 2, d, n);
    return cmd(OP_WRITE_REG, args, n + 2, pre_us);
}
static int reg_r(uint16_t a, uint8_t *d, size_t n, unsigned pre_us)
{
    uint8_t tx[40] = {OP_READ_REG, a >> 8, a & 0xFF, 0}, rx[40];
    if (xfer(tx, rx, n + 4, pre_us)) return -1;
    memcpy(d, rx + 4, n);
    return 0;
}
static int buf_r(uint8_t off, uint8_t *d, size_t n, unsigned pre_us)
{
    uint8_t tx[300] = {OP_READ_BUF, off, 0}, rx[300];
    if (xfer(tx, rx, n + 3, pre_us)) return -1;
    memcpy(d, rx + 3, n);
    return 0;
}
static uint8_t get_status(void)
{
    uint8_t tx[2] = {OP_GET_STATUS, 0}, rx[2] = {0};
    xfer(tx, rx, 2, 200);
    return rx[1];
}
static uint16_t get_irq(unsigned pre)
{
    uint8_t d[2] = {0};
    cmd_read(OP_GET_IRQ, d, 2, pre);
    return (uint16_t)(d[0] << 8 | d[1]);
}
static void clr_irq(uint16_t m, unsigned pre)
{
    uint8_t a[2] = {m >> 8, m & 0xFF};
    cmd(OP_CLR_IRQ, a, 2, pre);
}

static int gpio_reset(void)
{
    struct gpiod_chip *chip = gpiod_chip_open("/dev/gpiochip0");
    if (!chip) return -1;
    struct gpiod_line_settings *s = gpiod_line_settings_new();
    gpiod_line_settings_set_direction(s, GPIOD_LINE_DIRECTION_OUTPUT);
    gpiod_line_settings_set_output_value(s, GPIOD_LINE_VALUE_ACTIVE);
    struct gpiod_line_config *lc = gpiod_line_config_new();
    unsigned off = RESET_GPIO;
    gpiod_line_config_add_line_settings(lc, &off, 1, s);
    struct gpiod_request_config *rc = gpiod_request_config_new();
    gpiod_request_config_set_consumer(rc, "wmbus-sx1261-reset");
    struct gpiod_line_request *req = gpiod_chip_request_lines(chip, rc, lc);
    int rv = -1;
    if (req) {
        gpiod_line_request_set_value(req, RESET_GPIO, GPIOD_LINE_VALUE_INACTIVE);
        sleep_us(10000);
        gpiod_line_request_set_value(req, RESET_GPIO, GPIOD_LINE_VALUE_ACTIVE);
        sleep_us(20000);
        gpiod_line_request_release(req); // line stays output-high
        rv = 0;
    }
    gpiod_request_config_free(rc);
    gpiod_line_config_free(lc);
    gpiod_line_settings_free(s);
    gpiod_chip_close(chip);
    return rv;
}

// Defaults = wM-Bus T1/C1. Env overrides (scan of other 868 MHz devices, still RX only):
// WMBUS_FREQ (Hz), WMBUS_BR (bps), WMBUS_FDEV (Hz), WMBUS_SYNC (hex, 1-8 bytes), WMBUS_LEN (fixed len), WMBUS_UDP_PORT
static uint8_t SYNC[8] = {0x55, 0x54, 0x3D};
static int sync_len = 3;
static unsigned long FREQ_HZ = FREQ_HZ_DEFAULT, BR_BPS = 100000, FDEV_HZ = 50000;
static uint8_t FIXED_LEN = 255;
static int udp_port = UDP_PORT;
static void env_overrides(void)
{
    const char *e;
    if ((e = getenv("WMBUS_FREQ"))) FREQ_HZ = strtoul(e, NULL, 0);
    if ((e = getenv("WMBUS_BR"))) BR_BPS = strtoul(e, NULL, 0);
    if ((e = getenv("WMBUS_FDEV"))) FDEV_HZ = strtoul(e, NULL, 0);
    if ((e = getenv("WMBUS_LEN"))) FIXED_LEN = (uint8_t)strtoul(e, NULL, 0);
    if ((e = getenv("WMBUS_UDP_PORT"))) udp_port = (int)strtoul(e, NULL, 0);
    if ((e = getenv("WMBUS_SYNC"))) {
        sync_len = 0;
        for (size_t i = 0; e[i] && e[i + 1] && sync_len < 8; i += 2) {
            char b[3] = {e[i], e[i + 1], 0};
            SYNC[sync_len++] = (uint8_t)strtoul(b, NULL, 16);
        }
    }
    if (FREQ_HZ < 863000000UL || FREQ_HZ > 870000000UL) { // calibration/image band of this setup
        logf_("FATAL: frequency %lu outside 863-870 MHz", FREQ_HZ);
        exit(3);
    }
}

static void set_pkt_len_params(uint8_t len)
{
    // preamble 32 bit (TX only), detector 16 bit, sync 24 bit, no addr, FIXED length, len, CRC off, no whitening
    uint8_t pp[9] = {0x00, 0x20, 0x05, (uint8_t)(8 * sync_len), 0x00, 0x00, len, 0x01, 0x00};
    cmd(OP_SET_PKT_PARAMS, pp, 9, 1000);
}

static int radio_init(void)
{
    if (gpio_reset()) {
        logf_("ERROR: GPIO%d reset failed", RESET_GPIO);
        return -1;
    }
    uint8_t a[8];
    a[0] = 0x00; // STDBY_RC
    cmd(OP_SET_STANDBY, a, 1, 1000);
    uint8_t stt = get_status();
    if (((stt >> 4) & 7) != 2) {
        logf_("ERROR: SX1261 not in STDBY_RC after reset (status 0x%02X)", stt);
        return -1;
    }
    a[0] = 0;
    a[1] = 0;
    cmd(OP_CLR_DEV_ERR, a, 2, 1000);
    a[0] = 0xD7; a[1] = 0xDB; // image calibration 863-870 MHz (as Semtech HAL)
    cmd(OP_CALIB_IMAGE, a, 2, 1000);
    sleep_us(10000);
    uint8_t err[2] = {0};
    cmd_read(OP_GET_DEV_ERR, err, 2, 1000);
    uint16_t de = err[0] << 8 | err[1];
    if (de & ~0x0020) // ignore bit5 (XOSC start, normal after reset w/o TCXO cmd)
        logf_("WARN: device errors 0x%04X", de);
    a[0] = 0x00; // GFSK
    cmd(OP_SET_PKT_TYPE, a, 1, 1000);
    uint32_t fr = (uint32_t)(((uint64_t)FREQ_HZ << 25) / 32000000ULL);
    uint8_t f[4] = {fr >> 24, fr >> 16, fr >> 8, fr};
    cmd(OP_SET_RF_FREQ, f, 4, 1000);
    // GFSK: BR = 32*32e6/100000 = 10240; no shaping; RX BW 312 kHz (0x19); Fdev 50 kHz
    uint32_t br = (uint32_t)(32ULL * 32000000ULL / BR_BPS);
    uint32_t fd = (uint32_t)(((uint64_t)FDEV_HZ << 25) / 32000000ULL);
    const char *ebw = getenv("WMBUS_RXBW");
    uint8_t rxbw = ebw ? (uint8_t)strtoul(ebw, NULL, 0) : 0x19; // 0x19 = 312 kHz, 0x0A = 234.3 kHz
    uint8_t mp[8] = {br >> 16, br >> 8, br, 0x00, rxbw, fd >> 16, fd >> 8, fd};
    cmd(OP_SET_MOD_PARAMS, mp, 8, 1000);
    set_pkt_len_params(FIXED_LEN);
    reg_w(REG_SYNC, SYNC, sync_len, 1000);
    const char *eg = getenv("WMBUS_RXGAIN");
    uint8_t g = eg ? (uint8_t)strtoul(eg, NULL, 0) : 0xCB; // 0xCB as Semtech HAL ("sensi adjust"), 0x96 = boosted
    reg_w(REG_RXGAIN, &g, 1, 1000);
    a[0] = 0x00; // don't stop timer on preamble
    cmd(OP_STOP_TIMER_PREAMBLE, a, 1, 1000);
    uint8_t irq[8] = {IRQ_ALL >> 8, IRQ_ALL & 0xFF, 0, 0, 0, 0, 0, 0}; // flags only, no DIO routing
    cmd(OP_SET_DIO_IRQ, irq, 8, 1000);
    uint8_t chk[8];
    reg_r(REG_SYNC, chk, sync_len, 1000);
    if (memcmp(chk, SYNC, sync_len)) {
        logf_("ERROR: sync word readback %02X%02X%02X", chk[0], chk[1], chk[2]);
        return -1;
    }
    logf_("SX1261 init OK: %.3f MHz GFSK %lu bps, Fdev %lu Hz, RXBW reg 0x%02X, RXGAIN 0x%02X, sync %d B, len %u, mode %s",
          FREQ_HZ / 1e6, BR_BPS, FDEV_HZ, rxbw, g, sync_len, FIXED_LEN, mode);
    return 0;
}

static void rx_arm(void)
{
    uint8_t a[3] = {0x00};
    cmd(OP_SET_STANDBY, a, 1, 300);
    set_pkt_len_params(!strcmp(mode, "long") ? 255 : FIXED_LEN);
    uint8_t b[2] = {0x00, 0x00};
    cmd(OP_SET_BUF_BASE, b, 2, 300);
    clr_irq(IRQ_ALL, 300);
    uint8_t r[3] = {0xFF, 0xFF, 0xFF}; // RX continuous
    cmd(OP_SET_RX, r, 3, 300);
}

static void emit(const uint8_t *d, size_t n, float rssi, const char *tag)
{
    char line[1200];
    struct timespec ts;
    clock_gettime(CLOCK_REALTIME, &ts);
    long long ms = (long long)ts.tv_sec * 1000 + ts.tv_nsec / 1000000;
    int k = snprintf(line, sizeof line, "%lld;0;%s;%.1f;0;%zu;", ms, tag, rssi, n);
    for (size_t i = 0; i < n && k < (int)sizeof line - 3; ++i) k += sprintf(line + k, "%02X", d[i]);
    line[k++] = '\n';
    struct sockaddr_in dst = {.sin_family = AF_INET, .sin_port = htons((uint16_t)udp_port)};
    dst.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
    sendto(udp, line, k, MSG_DONTWAIT, (struct sockaddr *)&dst, sizeof dst);
}

static float pkt_rssi(void)
{
    uint8_t ps[3] = {0};
    cmd_read(OP_GET_PKT_STATUS, ps, 3, 100); // rxStatus, rssiSync, rssiAvg
    return -ps[1] / 2.0f;
}

// ---- wM-Bus length from the first air bytes ----
static const int8_t DEC6[64] = {
    [0x16] = 0, [0x0D] = 1, [0x0E] = 2, [0x0B] = 3, [0x1C] = 4, [0x19] = 5, [0x1A] = 6, [0x13] = 7,
    [0x2C] = 8, [0x25] = 9, [0x26] = 10, [0x23] = 11, [0x34] = 12, [0x31] = 13, [0x32] = 14, [0x29] = 15};
static int valid6(uint8_t c)
{
    static const uint8_t ok[16] = {0x16, 0x0D, 0x0E, 0x0B, 0x1C, 0x19, 0x1A, 0x13,
                                   0x2C, 0x25, 0x26, 0x23, 0x34, 0x31, 0x32, 0x29};
    for (int i = 0; i < 16; ++i)
        if (ok[i] == c) return 1;
    return 0;
}
// returns needed air bytes after sync, 0 if unknown/invalid
static int needed_air_bytes(const uint8_t *b, int have)
{
    if (have >= 3 && b[0] == 0x54 && b[1] == 0xCD) { // C1 frame A
        int L = b[2], nb = 1 + (L - 9 + 15) / 16;
        return 2 + L + 1 + 2 * nb;
    }
    if (have >= 3 && b[0] == 0x54 && b[1] == 0x3D) // C1 frame B
        return 2 + b[2] + 1;
    if (have >= 2) { // T1: 12 bits -> first byte (L)
        uint8_t h = b[0] >> 2, l = ((b[0] & 3) << 4) | (b[1] >> 4);
        if (!valid6(h) || !valid6(l)) return 0;
        int L = (DEC6[h] << 4) | DEC6[l];
        if (L < 9) return 0;
        int nb = 1 + (L - 9 + 15) / 16;
        int dec = L + 1 + 2 * nb;
        return (dec * 12 + 7) / 8;
    }
    return 0;
}

static void loop_fixed(int probe)
{
    rx_arm();
    uint64_t last_health = now_us();
    while (!stop_flag) {
        uint16_t irq = get_irq(150);
        if (irq & IRQ_SYNC && probe) {
            uint64_t t0 = now_us();
            uint8_t p = 0, lp = 0xFF;
            while (now_us() - t0 < 30000) {
                reg_r(REG_RX_PTR, &p, 1, 100);
                if (p != lp) {
                    logf_("probe t=%5llu us ptr=%3u", (unsigned long long)(now_us() - t0), p);
                    lp = p;
                }
                sleep_us(1000);
            }
        }
        if (irq & IRQ_RX_DONE) {
            uint8_t bs[2] = {0}, d[256];
            cmd_read(OP_GET_RXBUF, bs, 2, 100);
            float rssi = pkt_rssi();
            int n = bs[0] ? bs[0] : 255;
            buf_r(bs[1], d, n, 100);
            emit(d, n, rssi, "sx1261");
            ++st_pkts;
            rx_arm();
        } else if (irq & IRQ_TIMEOUT) {
            rx_arm();
        }
        sleep_us(2000);
        if (now_us() - last_health > 1000000) {
            last_health = now_us();
            uint8_t chk[8];
            reg_r(REG_SYNC, chk, sync_len, 200);
            uint8_t s = get_status();
            if (memcmp(chk, SYNC, sync_len) || ((s >> 4) & 7) != 5) { // 5 = RX
                logf_("health: sync %02X%02X%02X status 0x%02X -> re-init", chk[0], chk[1], chk[2], s);
                ++st_reinit;
                if (radio_init() == 0) rx_arm();
            }
        }
    }
}

// Long mode: keep the length register ahead of the write pointer, read the buffer as a ring.
static void loop_long(void)
{
    rx_arm();
    uint64_t last_health = now_us(), last_stat = now_us();
    static uint8_t frame[1024];
    while (!stop_flag) {
        uint16_t irq = get_irq(150);
        if (irq & IRQ_SYNC) {
            uint64_t t0 = now_us();
            int got = 0, need = 0, rd = 0; // rd = ring read offset
            uint8_t len_reg = 255, wp = 0;
            float rssi = 0;
            int rssi_done = 0, ended = 0;
            uint64_t last_move = now_us();
            while (!stop_flag) {
                reg_r(REG_RX_PTR, &wp, 1, 60);
                int avail = (uint8_t)(wp - rd); // bytes written since rd (ring of 256)
                if (avail > 0) {
                    if (avail > 200) ++st_overrun;
                    uint8_t tmp[256];
                    int first = 256 - rd < avail ? 256 - rd : avail;
                    buf_r((uint8_t)rd, tmp, first, 60);
                    if (avail > first) buf_r(0, tmp + first, avail - first, 60);
                    if (got + avail > (int)sizeof frame) avail = sizeof frame - got;
                    memcpy(frame + got, tmp, avail);
                    got += avail;
                    rd = (rd + avail) & 0xFF;
                    last_move = now_us();
                    if (!need) {
                        need = needed_air_bytes(frame, got);
                        if (!need && got >= 3) { // false sync / invalid L field: give up at once
                            ++st_falsesync;
                            break;
                        }
                    }
                    if (!rssi_done && got > 8) {
                        uint8_t r = 0;
                        cmd_read(0x15, &r, 1, 60); // GetRssiInst during packet
                        rssi = -r / 2.0f;
                        rssi_done = 1;
                    }
                }
                if (need && got >= need + TAIL_MARGIN) break; // pointer runs slightly ahead of the data
                // keep the radio from finishing the fixed-length packet early
                if (!need || need > 255) {
                    uint8_t want = (uint8_t)(wp + 160);
                    if (need && need + TAIL_MARGIN - got < 160) want = (uint8_t)(need + TAIL_MARGIN); // final length mod 256
                    if (want != len_reg) {
                        reg_w(REG_PLD_LEN, &want, 1, 60);
                        len_reg = want;
                    }
                }
                if (get_irq(60) & IRQ_RX_DONE) {
                    ended = 1;
                    // read whatever is left
                    reg_r(REG_RX_PTR, &wp, 1, 60);
                    int left = (uint8_t)(wp - rd);
                    if (left > 0 && got + left <= (int)sizeof frame) {
                        uint8_t tmp[256];
                        int first = 256 - rd < left ? 256 - rd : left;
                        buf_r((uint8_t)rd, tmp, first, 60);
                        if (left > first) buf_r(0, tmp + first, left - first, 60);
                        memcpy(frame + got, tmp, left);
                        got += left;
                    }
                    break;
                }
                if (now_us() - last_move > 15000 || now_us() - t0 > 120000) {
                    ++st_timeouts;
                    break;
                }
                sleep_us(3000);
            }
            (void)ended;
            if (need && got > need + TAIL_MARGIN) got = need + TAIL_MARGIN;
            if (got > 0 && need) {
                emit(frame, got, rssi, "sx1261");
                ++st_pkts;
                st_bytes += got;
                if (got > 255) ++st_long;
            }
            rx_arm();
        } else if (irq & (IRQ_RX_DONE | IRQ_TIMEOUT)) {
            rx_arm();
        }
        sleep_us(1000);
        uint64_t now = now_us();
        if (now - last_health > 1000000) {
            last_health = now;
            uint8_t chk[8];
            reg_r(REG_SYNC, chk, sync_len, 200);
            uint8_t s = get_status();
            if (memcmp(chk, SYNC, sync_len) || ((s >> 4) & 7) != 5) {
                logf_("health: sync %02X%02X%02X status 0x%02X -> re-init", chk[0], chk[1], chk[2], s);
                ++st_reinit;
                if (radio_init() == 0) rx_arm();
            }
        }
        if (now - last_stat > 600000000ULL) {
            last_stat = now;
            logf_("stats: pkts=%lu long(>255B)=%lu bytes=%lu overrun=%lu timeouts=%lu falsesync=%lu reinit=%lu", st_pkts,
                  st_long, st_bytes, st_overrun, st_timeouts, st_falsesync, st_reinit);
        }
    }
}

static void on_sig(int s)
{
    (void)s;
    stop_flag = 1;
}

int main(int argc, char **argv)
{
    if (argc > 1) mode = argv[1];
    signal(SIGINT, on_sig);
    signal(SIGTERM, on_sig);
    setvbuf(stderr, NULL, _IOLBF, 0);
    env_overrides();
    spi = open(SPI_DEV, O_RDWR);
    if (spi < 0) {
        perror(SPI_DEV);
        return 1;
    }
    uint8_t m = SPI_MODE_0, bpw = 8;
    uint32_t hz = SPI_HZ;
    ioctl(spi, SPI_IOC_WR_MODE, &m);
    ioctl(spi, SPI_IOC_WR_BITS_PER_WORD, &bpw);
    ioctl(spi, SPI_IOC_WR_MAX_SPEED_HZ, &hz);
    udp = socket(AF_INET, SOCK_DGRAM | SOCK_CLOEXEC, 0);
    int pol = sched_getscheduler(0);
    logf_("wmbus-sx1261 start, mode=%s, sched=%s", mode, pol == SCHED_FIFO ? "FIFO" : "OTHER");
    if (radio_init()) return 2;
    if (!strcmp(mode, "long"))
        loop_long();
    else
        loop_fixed(!strcmp(mode, "probe"));
    uint8_t a = 0x00;
    cmd(OP_SET_STANDBY, &a, 1, 1000);
    logf_("stop: pkts=%lu long=%lu overrun=%lu timeouts=%lu falsesync=%lu reinit=%lu", st_pkts, st_long, st_overrun,
          st_timeouts, st_falsesync, st_reinit);
    return 0;
}

