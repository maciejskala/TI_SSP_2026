#!/usr/bin/env python3
"""UDP constant-rate flow with a per-packet log on both ends.

Started by traffic/scenario.py inside Mininet hosts. It also runs on its own:

    python3 traffic/udpflow.py recv --port 16384 --log rx.csv
    python3 traffic/udpflow.py send --dst 10.0.0.100 --port 16384 \\
            --pps 50 --size 172 --periods 0:30 --log tx.csv

Every datagram carries a sequence number and its send time. Sender and
receiver read the same clock - CLOCK_MONOTONIC of the machine, because Mininet
hosts are namespaces of one kernel - so the one-way delay of a packet is simply
receive time minus send time, with no clock synchronisation. This holds in
Mininet only, not between two real machines.

Logs (CSV, one line per packet):
    sender:    seq,tx_ns                 first line: # ... t0_mono_ns=<time zero>
    receiver:  seq,tx_ns,rx_ns,bytes     in order of arrival
Loss, delay, jitter and reordering are computed from the two logs by
traffic/scenario.py.

Standard library only.
"""

import argparse
import signal
import socket
import struct
import sys
import time

HEADER = struct.Struct('!IQ')       # sequence number, send time in ns (CLOCK_MONOTONIC)
LATE = 0.1                          # s; further behind schedule than this: skip, do not burst


class Stop(Exception):
    """Raised from the signal handler to leave the send / receive loop."""


def _stop(_signum, _frame):
    raise Stop()


def parse_periods(text):
    """'0:30,45:60' -> [(0.0, 30.0), (45.0, 60.0)], seconds relative to time zero."""
    periods = []
    for part in text.split(','):
        begin, _, end = part.partition(':')
        begin, end = float(begin), float(end)
        if end <= begin:
            raise argparse.ArgumentTypeError('empty period %r' % part)
        periods.append((begin, end))
    return periods


def send(args):
    now_mono, now_wall = time.monotonic(), time.time()
    # Time zero on the monotonic clock; --t0 is given as wall-clock time.
    t0 = now_mono + (args.t0 - now_wall if args.t0 else 0.0)
    interval = 1.0 / args.pps
    padding = b'\0' * (args.size - HEADER.size)
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    target = (args.dst, args.port)
    seq = 0
    with open(args.log, 'w', buffering=1 << 16) as log:
        log.write('# udpflow send t0_mono_ns=%d size=%d pps=%g dst=%s port=%d\n'
                  % (round(t0 * 1e9), args.size, args.pps, args.dst, args.port))
        try:
            for begin, end in args.periods:
                k = 0
                while True:
                    due = t0 + begin + k * interval
                    if due >= t0 + end:
                        break
                    now = time.monotonic()
                    if due > now:
                        time.sleep(due - now)
                    elif now - due > LATE:
                        k = int((now - t0 - begin) / interval) + 1
                        continue
                    tx_ns = time.monotonic_ns()
                    try:
                        sock.sendto(HEADER.pack(seq & 0xffffffff, tx_ns) + padding, target)
                    except OSError:
                        pass                    # e.g. no route: logged as sent, counted as lost
                    log.write('%d,%d\n' % (seq, tx_ns))
                    seq += 1
                    k += 1
        except Stop:
            pass
    return 0


def recv(args):
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4 << 20)
    sock.bind(('', args.port))
    with open(args.log, 'w', buffering=1 << 16) as log:
        log.write('# udpflow recv port=%d\n' % args.port)
        try:
            while True:
                data = sock.recv(65535)
                rx_ns = time.monotonic_ns()
                if len(data) < HEADER.size:
                    continue
                seq, tx_ns = HEADER.unpack_from(data)
                log.write('%d,%d,%d,%d\n' % (seq, tx_ns, rx_ns, len(data)))
        except Stop:
            pass
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    sub = parser.add_subparsers(dest='mode', required=True)

    p_send = sub.add_parser('send', help='send a constant-rate UDP flow')
    p_send.add_argument('--dst', required=True, help='destination IP address')
    p_send.add_argument('--port', type=int, required=True)
    p_send.add_argument('--pps', type=float, required=True, help='packets per second')
    p_send.add_argument('--size', type=int, required=True,
                        help='UDP payload in bytes (at least %d)' % HEADER.size)
    p_send.add_argument('--periods', type=parse_periods, default=[(0.0, 10.0)],
                        help='when to send, seconds from time zero: 0:30,45:60 (default 0:10)')
    p_send.add_argument('--t0', type=float, default=None,
                        help='time zero as wall-clock seconds since the epoch (default: now)')
    p_send.add_argument('--log', required=True)

    p_recv = sub.add_parser('recv', help='receive and log until terminated')
    p_recv.add_argument('--port', type=int, required=True)
    p_recv.add_argument('--log', required=True)

    args = parser.parse_args()
    if args.mode == 'send' and (args.size < HEADER.size or args.pps <= 0):
        parser.error('--size must be at least %d and --pps positive' % HEADER.size)
    signal.signal(signal.SIGTERM, _stop)
    signal.signal(signal.SIGINT, _stop)
    return send(args) if args.mode == 'send' else recv(args)


if __name__ == '__main__':
    sys.exit(main())
