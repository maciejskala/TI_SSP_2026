"""Scenario runner: generated traffic and scheduled uplink events on the running topology.

A scenario is a JSON file (traffic/scenarios/) listing flows - who sends what
to whom, from when to when, with which pauses - and events on the uplinks
(degrade, restore, fail, recover). topology/topo.py runs it:

    sudo python3 topology/topo.py --static --scenario traffic/scenarios/mixed.json
    sudo python3 topology/topo.py --scenario traffic/scenarios/mixed.json     # with the controller

or, from the Mininet CLI of topo.py:  scenario traffic/scenarios/mixed.json

The same file with the same seed gives the same traffic every time, so a run
with static rules and a run with the controller can be compared.

Flow types
    voice   UDP, 50 packets/s of 172 bytes (a G.711 call, about 80 kb/s on the wire)
    video   UDP, 1200-byte packets at 2 Mb/s
    bulk    TCP as fast as the path allows (iperf3), or capped with rate_mbps
    web     TCP transfers of a fixed size separated by think time (iperf3)

Results, in results/<scenario>-<time>/
    flows.csv      one line per flow: loss, delay, jitter, throughput
    timeline.csv   the same per flow and second
    transfers.csv  one line per web transfer: completion time
    uplinks.csv    load of every uplink in both directions, per second
    events.csv     what was done to the uplinks and when
    run.json       mode, uplink parameters, the scenario with all defaults filled in
    raw/           per-packet logs and iperf3 reports

UDP numbers come from per-packet logs of traffic/udpflow.py; times are those of
the sending and receiving application. TCP numbers come from iperf3.

Standard library only; this module does not import Mininet. The runner gets
the network and the Uplinks object of topo.py.
"""

import csv
import datetime
import heapq
import itertools
import json
import os
import random
import shutil
import subprocess
import sys
import threading
import time
import traceback

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
UDPFLOW = os.path.join(HERE, 'udpflow.py')

TICK = 0.02             # s, resolution of the scheduler
LEAD = 1.5              # s between starting the receivers and time zero
DRAIN = 1.0             # s to wait for packets still in flight at the end
MIN_THINK = 0.2         # s, shortest pause between two web transfers

# type -> (transport, defaults). UDP flows are defined by packet size and
# either pps or rate_kbps (payload rate).
FLOW_TYPES = {
    'voice': ('udp', dict(size=172, pps=50.0)),
    'video': ('udp', dict(size=1200, rate_kbps=2000.0)),
    'bulk': ('tcp', dict()),
    'web': ('tcp', dict(bytes=500000, interval=5.0)),
}
# Destination port of the n-th flow of a type is base + n: the controller can
# classify generated traffic by port range.
PORT_BASE = {'voice': 16384, 'video': 20000, 'bulk': 5201, 'web': 8001}
TYPE_KEYS = {
    'voice': {'size', 'pps', 'rate_kbps'},
    'video': {'size', 'pps', 'rate_kbps'},
    'bulk': {'rate_mbps'},
    'web': {'bytes', 'interval'},
}
COMMON_KEYS = {'name', 'type', 'src', 'dst', 'start', 'stop', 'on', 'off', 'random', 'port'}
EVENT_KINDS = ('degrade', 'restore', 'fail', 'recover', 'uplink')
DEGRADE_KEYS = ('delay', 'jitter', 'loss', 'bw', 'queue')


class ScenarioError(ValueError):
    pass


# ---------------------------------------------------------------------------
# Scenario file
# ---------------------------------------------------------------------------
def load(path):
    try:
        with open(path) as handle:
            raw = json.load(handle)
    except OSError as exc:
        raise ScenarioError('cannot read %s: %s' % (path, exc.strerror))
    except ValueError as exc:
        raise ScenarioError('%s is not valid JSON: %s' % (path, exc))
    return normalise(raw, os.path.splitext(os.path.basename(path))[0])


def _number(item, key, where, minimum=None, above=None):
    value = item[key]
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ScenarioError('%s: %r must be a number' % (where, key))
    if minimum is not None and value < minimum:
        raise ScenarioError('%s: %r must be at least %g' % (where, key, minimum))
    if above is not None and value <= above:
        raise ScenarioError('%s: %r must be greater than %g' % (where, key, above))
    return float(value)


def normalise(raw, default_name='scenario'):
    """Check a scenario and fill in every default. Returns a plain dict."""
    if not isinstance(raw, dict):
        raise ScenarioError('a scenario is a JSON object')
    if 'duration' not in raw:
        raise ScenarioError("'duration' (seconds) is required")
    duration = _number(raw, 'duration', 'scenario', above=0)
    scenario = dict(name=str(raw.get('name', default_name)),
                    description=str(raw.get('description', '')),
                    duration=duration, seed=int(raw.get('seed', 1)), flows=[], events=[])

    count = {}
    names = set()
    for index, item in enumerate(raw.get('flows', [])):
        where = 'flow %d' % (index + 1)
        if not isinstance(item, dict) or item.get('type') not in FLOW_TYPES:
            raise ScenarioError("%s: 'type' must be one of %s" % (where, ', '.join(FLOW_TYPES)))
        kind = item['type']
        where = 'flow %d (%s)' % (index + 1, item.get('name', kind))
        unknown = set(item) - COMMON_KEYS - TYPE_KEYS[kind]
        if unknown:
            raise ScenarioError('%s: unknown key %s' % (where, ', '.join(sorted(unknown))))
        if 'src' not in item:
            raise ScenarioError("%s: 'src' is required" % where)
        transport, defaults = FLOW_TYPES[kind]
        number = count.get(kind, 0)
        count[kind] = number + 1
        flow = dict(name=str(item.get('name', '%s-%s' % (kind, item['src']))), type=kind,
                    transport=transport, src=str(item['src']), dst=str(item.get('dst', 'srv')),
                    port=int(item.get('port', PORT_BASE[kind] + number)),
                    random=bool(item.get('random', False)))
        if flow['name'] in names:
            raise ScenarioError('%s: name %r is used twice, give the flows a "name"'
                                % (where, flow['name']))
        if not all(c.isalnum() or c in '-_.' for c in flow['name']):
            raise ScenarioError('%s: name may contain letters, digits, - _ . only' % where)
        names.add(flow['name'])
        if flow['src'] == flow['dst']:
            raise ScenarioError('%s: src and dst are the same node' % where)

        flow['start'] = _number(item, 'start', where, minimum=0) if 'start' in item else 0.0
        flow['stop'] = min(_number(item, 'stop', where, above=0), duration) \
            if 'stop' in item else duration
        if flow['start'] >= flow['stop']:
            raise ScenarioError('%s: start must be before stop and before the end '
                                'of the scenario' % where)
        if ('on' in item) != ('off' in item):
            raise ScenarioError("%s: 'on' and 'off' go together" % where)
        if 'on' in item:
            if kind == 'web':
                raise ScenarioError("%s: a web flow pauses by 'interval', not on/off" % where)
            flow['on'] = _number(item, 'on', where, above=0)
            flow['off'] = _number(item, 'off', where, above=0)

        if transport == 'udp':
            flow['size'] = int(_number(item, 'size', where, minimum=12)) \
                if 'size' in item else defaults['size']
            if 'pps' in item and 'rate_kbps' in item:
                raise ScenarioError("%s: give 'pps' or 'rate_kbps', not both" % where)
            if 'pps' in item:
                flow['pps'] = _number(item, 'pps', where, above=0)
            elif 'rate_kbps' in item or 'rate_kbps' in defaults:
                rate = _number(item, 'rate_kbps', where, above=0) \
                    if 'rate_kbps' in item else defaults['rate_kbps']
                flow['pps'] = rate * 1000.0 / 8.0 / flow['size']
            else:
                flow['pps'] = defaults['pps']
            flow['rate_kbps'] = round(flow['pps'] * flow['size'] * 8 / 1000.0, 3)
        elif kind == 'bulk':
            if 'rate_mbps' in item:
                flow['rate_mbps'] = _number(item, 'rate_mbps', where, above=0)
        else:
            flow['bytes'] = int(_number(item, 'bytes', where, minimum=1)) \
                if 'bytes' in item else defaults['bytes']
            flow['interval'] = _number(item, 'interval', where, above=0) \
                if 'interval' in item else defaults['interval']
        scenario['flows'].append(flow)

    for index, item in enumerate(raw.get('events', [])):
        where = 'event %d' % (index + 1)
        if not isinstance(item, dict) or item.get('do') not in EVENT_KINDS:
            raise ScenarioError("%s: 'do' must be one of %s" % (where, ', '.join(EVENT_KINDS)))
        if 'at' not in item or 'uplink' not in item:
            raise ScenarioError("%s: 'at' (seconds) and 'uplink' are required" % where)
        event = dict(at=_number(item, 'at', where, minimum=0), do=item['do'],
                     uplink=str(item['uplink']))
        if event['at'] > duration:
            raise ScenarioError('%s: at %g s is after the end of the scenario' % (where, event['at']))
        options = {key: item[key] for key in item if key not in ('at', 'do', 'uplink')}
        if event['do'] == 'degrade':
            unknown = set(options) - set(DEGRADE_KEYS)
            if unknown or not options:
                raise ScenarioError('%s: degrade takes %s' % (where, ', '.join(DEGRADE_KEYS)))
            event['options'] = options
        elif options:
            raise ScenarioError('%s: %s takes no parameters' % (where, event['do']))
        scenario['events'].append(event)
    scenario['events'].sort(key=lambda event: event['at'])
    if not scenario['flows'] and not scenario['events']:
        raise ScenarioError('the scenario has no flows and no events')
    return scenario


def default_outdir(scenario):
    stamp = datetime.datetime.now().strftime('%Y%m%d-%H%M%S')
    return os.path.join(REPO, 'results', '%s-%s' % (scenario['name'], stamp))


def show_path(path):
    """Relative to the current directory when it is below it, else absolute."""
    relative = os.path.relpath(path)
    return os.path.abspath(path) if relative.startswith('..') else relative


def flow_rng(scenario, flow):
    """Each flow has its own random stream, so adding a flow to a scenario
    does not change the timing of the others."""
    return random.Random('%d/%s' % (scenario['seed'], flow['name']))


def active_periods(flow, rng):
    """[(begin, end), ...] in seconds from time zero during which the flow sends."""
    start, stop = flow['start'], flow['stop']
    if 'on' not in flow:
        return [(start, stop)]
    whole = flow['transport'] == 'tcp'      # iperf3 runs for whole seconds
    periods = []
    t = start
    while t < stop:
        on = rng.expovariate(1.0 / flow['on']) if flow['random'] else flow['on']
        off = rng.expovariate(1.0 / flow['off']) if flow['random'] else flow['off']
        on = max(1.0, round(on)) if whole else max(0.2, on)
        end = min(t + on, stop)
        if end - t >= (1.0 if whole else 0.05):
            periods.append((round(t, 3), round(end, 3)))
        t = end + max(off, 0.5 if whole else 0.0)
    return periods


# ---------------------------------------------------------------------------
# Runner
# ---------------------------------------------------------------------------
class Runner(threading.Thread):
    """Runs one scenario. start() it and join(); stop() ends it early.

    net      Mininet network (net[name] is a node with popen() and IP())
    uplinks  the Uplinks object of topology/topo.py
    mode     free text stored with the results, e.g. 'static' or 'controller'
    log      function taking one line of text
    """

    def __init__(self, net, uplinks, scenario, outdir=None, mode='', log=None):
        threading.Thread.__init__(self, name='scenario', daemon=True)
        self.net = net
        self.uplinks = uplinks
        self.scenario = scenario
        self.outdir = outdir or default_outdir(scenario)
        self.mode = mode
        self.log = log or (lambda line: sys.stdout.write(line + '\n'))
        self.error = None
        self.results = None
        self._halt = threading.Event()
        self._procs = []            # (process, output file or None)
        self._events = []           # (seconds from time zero, text)
        self._runs = []             # iperf3 client runs, finished and running
        self._t0 = None             # time zero on the monotonic clock
        self._check()

    # -- public -------------------------------------------------------------
    def stop(self):
        self._halt.set()

    def now(self):
        """Seconds from time zero (negative before it), or None before start."""
        return None if self._t0 is None else time.monotonic() - self._t0

    def run(self):
        try:
            self._run()
        except Exception as exc:        # report, never kill the caller's CLI
            self.error = exc
            self.log('*** scenario %s failed: %s' % (self.scenario['name'], exc))
            try:
                with open(os.path.join(self.outdir, 'error.txt'), 'w') as handle:
                    handle.write(traceback.format_exc())
            except OSError:
                pass
        finally:
            self._terminate([proc for proc, _ in self._procs])
            self._close_files()

    # -- preparation --------------------------------------------------------
    def _check(self):
        """Fail before anything is started: unknown nodes, uplinks, options."""
        for flow in self.scenario['flows']:
            for node in (flow['src'], flow['dst']):
                if node not in self.net:
                    raise ScenarioError('flow %s: no node %r in the topology' % (flow['name'], node))
        for event in self.scenario['events']:
            if not (event['do'] == 'restore' and event['uplink'].lower() == 'all'):
                event['uplink'] = self.uplinks.name(event['uplink'])
            if event['do'] == 'degrade':
                event['changes'] = self.uplinks.changes(event['options'])
        if any(flow['transport'] == 'tcp' for flow in self.scenario['flows']) \
                and not shutil.which('iperf3'):
            raise ScenarioError('iperf3 is needed for bulk and web flows (sudo apt install iperf3)')

    def _popen(self, node, command, out_path=None):
        handle = open(out_path, 'w') if out_path else None
        proc = self.net[node].popen(command, stdout=handle or subprocess.DEVNULL,
                                    stderr=subprocess.STDOUT)
        self._procs.append((proc, handle))
        return proc

    def _raw(self, name):
        return os.path.join(self.outdir, 'raw', name)

    def _note(self, text, t=None):
        t = self.now() if t is None else t
        self._events.append((t, text))
        self.log('[%6.1f s] %s' % (t, text))

    # -- main loop ----------------------------------------------------------
    def _run(self):
        scenario = self.scenario
        duration = scenario['duration']
        os.makedirs(os.path.join(self.outdir, 'raw'), exist_ok=True)
        primary = getattr(self.uplinks, 'primary', None)
        with open(os.path.join(self.outdir, 'run.json'), 'w') as handle:
            json.dump(dict(started=datetime.datetime.now().isoformat(timespec='seconds'),
                           mode=self.mode, primary=primary,
                           uplinks={name: dict(params)
                                    for name, params in self.uplinks.params.items()},
                           scenario={key: value for key, value in scenario.items()}),
                      handle, indent=2, default=str)

        self.log('*** Scenario %s: %g s, %d flows, %d events -> %s'
                 % (scenario['name'], duration, len(scenario['flows']),
                    len(scenario['events']), show_path(self.outdir)))

        # Receivers and servers first, then the senders, which wait for time zero.
        servers, senders = [], []
        for flow in scenario['flows']:
            if flow['transport'] == 'udp':
                servers.append(self._popen(
                    flow['dst'], [sys.executable, UDPFLOW, 'recv', '--port', str(flow['port']),
                                  '--log', self._raw(flow['name'] + '.rx.csv')],
                    self._raw(flow['name'] + '.recv.out')))
            else:
                servers.append(self._popen(flow['dst'], ['iperf3', '-s', '-p', str(flow['port'])]))
        time.sleep(LEAD / 2)
        t0_wall = time.time() + LEAD / 2
        self._t0 = time.monotonic() + LEAD / 2

        heap = []
        order = itertools.count()

        def at(when, func, *args):
            heapq.heappush(heap, (when, next(order), func, args))

        for flow in scenario['flows']:
            rng = flow_rng(scenario, flow)
            if flow['transport'] == 'udp':
                periods = active_periods(flow, rng)
                flow['periods'] = periods
                if not periods:
                    continue
                senders.append(self._popen(
                    flow['src'],
                    [sys.executable, UDPFLOW, 'send', '--dst', self.net[flow['dst']].IP(),
                     '--port', str(flow['port']), '--pps', '%.6f' % flow['pps'],
                     '--size', str(flow['size']), '--t0', '%.6f' % t0_wall,
                     '--periods', ','.join('%g:%g' % p for p in periods),
                     '--log', self._raw(flow['name'] + '.tx.csv')],
                    self._raw(flow['name'] + '.send.out')))
            elif flow['type'] == 'bulk':
                flow['periods'] = active_periods(flow, rng)
                for begin, end in flow['periods']:
                    at(begin, self._start_tcp, flow, dict(seconds=int(round(end - begin))))
            else:
                flow['rng'] = rng
                at(flow['start'], self._start_tcp, flow, dict(nbytes=flow['bytes']))
        for event in scenario['events']:
            at(event['at'], self._event, event)

        while self.now() < 0:
            time.sleep(TICK)
        self._note('scenario start')
        sampler = _UplinkSampler(self.uplinks)
        next_sample = 1.0
        while not self._halt.is_set():
            now = self.now()
            if now >= duration:
                break
            if now >= next_sample:
                sampler.sample(self.now())
                next_sample += 1.0
            while heap and heap[0][0] <= now:
                _, _, func, args = heapq.heappop(heap)
                func(*args)
            self._poll_tcp(at)
            time.sleep(TICK)
        stopped = self._halt.is_set()
        self._note('scenario stopped' if stopped else 'scenario end')
        sampler.sample(self.now())

        # Let running transfers finish, then stop what is left.
        deadline = time.monotonic() + (0.2 if stopped else 3.0)
        while any(run['t_end'] is None for run in self._runs) and time.monotonic() < deadline:
            self._poll_tcp(None)
            time.sleep(TICK)
        for run in self._runs:
            if run['t_end'] is None:
                run['interrupted'] = True
        self._terminate(senders + [run['proc'] for run in self._runs])
        time.sleep(DRAIN)
        self._terminate(servers)
        self._close_files()
        self._reset_uplinks(primary)

        self.results = self._analyse(sampler, self.now() if stopped else duration)
        self.log(format_summary(self.results, show_path(self.outdir)))

    # -- actions ------------------------------------------------------------
    def _start_tcp(self, flow, what):
        number = sum(1 for run in self._runs if run['flow'] is flow)
        path = self._raw('%s.%03d.json' % (flow['name'], number))
        command = ['iperf3', '-c', self.net[flow['dst']].IP(), '-p', str(flow['port']), '-J']
        if 'seconds' in what:
            command += ['-t', str(max(1, what['seconds']))]
        else:
            # iperf3 sends whole blocks; 8 kB blocks keep the size close to the one asked for.
            command += ['-n', str(what['nbytes']), '-l', '8K']
        if flow.get('rate_mbps'):
            command += ['-b', '%gM' % flow['rate_mbps']]
        proc = self._popen(flow['src'], command, path)
        self._runs.append(dict(flow=flow, proc=proc, path=path, t=self.now(), t_end=None,
                               interrupted=False))

    def _poll_tcp(self, at):
        for run in self._runs:
            if run['t_end'] is not None or run['proc'].poll() is None:
                continue
            run['t_end'] = self.now()
            flow = run['flow']
            if flow['type'] == 'web' and at is not None:
                rng = flow['rng']
                think = rng.expovariate(1.0 / flow['interval']) if flow['random'] \
                    else flow['interval']
                when = run['t_end'] + max(MIN_THINK, think)
                if when < flow['stop']:
                    at(when, self._start_tcp, flow, dict(nbytes=flow['bytes']))

    def _event(self, event):
        kind, name = event['do'], event['uplink']
        text = '%s %s' % (kind, name)
        started = self.now()
        try:
            if kind == 'degrade':
                text += ' ' + ' '.join('%s=%s' % item for item in event['options'].items())
                self.uplinks.shape(name, **event['changes'])
            elif kind == 'restore':
                for one in (sorted(self.uplinks.links) if name.lower() == 'all' else [name]):
                    self.uplinks.restore(one)
            elif kind == 'fail':
                self.uplinks.set_state(name, False)
            elif kind == 'recover':
                self.uplinks.set_state(name, True)
            elif self.uplinks.static:
                self.uplinks.set_primary(name)
                text += ' (static rules now use uplink %s)' % name
            else:
                text += ' skipped: the controller chooses the uplink'
        except Exception as exc:        # an uplink command must not end the run
            text += ' FAILED: %s' % exc
        self._note(text, started)

    def _reset_uplinks(self, primary):
        """Leave the uplinks as the scenario found them."""
        touched = set()
        for event in self.scenario['events']:
            if event['do'] in ('degrade', 'restore', 'fail', 'recover'):
                touched.update(sorted(self.uplinks.links) if event['uplink'].lower() == 'all'
                               else [event['uplink']])
        for name in sorted(touched):
            self.uplinks.restore(name)
            self.uplinks.set_state(name, True)
        if self.uplinks.static and primary and self.uplinks.primary != primary:
            self.uplinks.set_primary(primary)
        if touched:
            self.log('*** uplink %s back to default parameters' % ', '.join(sorted(touched)))

    def _terminate(self, procs):
        alive = [proc for proc in procs if proc.poll() is None]
        for proc in alive:
            proc.terminate()
        deadline = time.monotonic() + 2.0
        for proc in alive:
            try:
                proc.wait(timeout=max(0.05, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                proc.kill()

    def _close_files(self):
        for _, handle in self._procs:
            if handle and not handle.closed:
                handle.close()

    # -- results ------------------------------------------------------------
    def _analyse(self, sampler, seconds):
        flows, timeline, transfers = [], [], []
        for flow in self.scenario['flows']:
            if flow['transport'] == 'udp':
                summary, rows = analyse_udp(flow, self._raw(flow['name'] + '.tx.csv'),
                                            self._raw(flow['name'] + '.rx.csv'))
            else:
                runs = [run for run in self._runs if run['flow'] is flow]
                summary, rows, done = analyse_tcp(flow, runs)
                transfers.extend(done)
            flows.append(summary)
            timeline.extend(rows)
        timeline.sort(key=lambda row: (row['t'], row['flow']))
        events = [dict(t='%.2f' % t, event=text) for t, text in self._events]
        results = dict(flows=flows, timeline=timeline, transfers=transfers,
                       uplinks=sampler.rows, events=events, seconds=seconds)
        write_csv(os.path.join(self.outdir, 'flows.csv'), FLOW_COLUMNS, flows)
        write_csv(os.path.join(self.outdir, 'timeline.csv'), TIMELINE_COLUMNS, timeline)
        write_csv(os.path.join(self.outdir, 'transfers.csv'), TRANSFER_COLUMNS, transfers)
        write_csv(os.path.join(self.outdir, 'uplinks.csv'), UPLINK_COLUMNS, sampler.rows)
        write_csv(os.path.join(self.outdir, 'events.csv'), ('t', 'event'), events)
        return results


class _UplinkSampler:
    """Load of every uplink in both directions, from the byte counters of the
    switch interfaces (read from sysfs: they are in the root namespace)."""

    def __init__(self, uplinks):
        self.uplinks = uplinks
        self.rows = []
        self.last_t = 0.0
        self.last = self._read()

    def _read(self):
        counters = {}
        for name in sorted(self.uplinks.links):
            for direction, intf in zip(('up', 'down'), self.uplinks.intfs(name)):
                try:
                    with open('/sys/class/net/%s/statistics/tx_bytes' % intf.name) as handle:
                        counters[name, direction] = int(handle.read())
                except (OSError, ValueError):
                    counters[name, direction] = None
        return counters

    def sample(self, now):
        counters = self._read()
        dt = now - self.last_t
        if dt <= 0:
            return
        for name in sorted(self.uplinks.links):
            row = dict(t='%.1f' % now, uplink=name,
                       state='up' if self.uplinks.is_up(name) else 'down',
                       bw_mbps='%g' % self.uplinks.params[name]['bw'])
            for direction in ('up', 'down'):
                new, old = counters[name, direction], self.last[name, direction]
                row[direction + '_mbps'] = '' if new is None or old is None \
                    else '%.3f' % ((new - old) * 8 / dt / 1e6)
            self.rows.append(row)
        self.last, self.last_t = counters, now


# ---------------------------------------------------------------------------
# Analysis
# ---------------------------------------------------------------------------
FLOW_COLUMNS = ('flow', 'type', 'src', 'dst', 'port', 'active_s', 'sent', 'received', 'loss_pct',
                'delay_ms', 'delay_p50_ms', 'delay_p95_ms', 'delay_p99_ms', 'delay_max_ms',
                'jitter_ms', 'reordered', 'duplicates', 'kbps', 'retransmits',
                'transfers', 'transfers_failed', 'transfer_s', 'transfer_p95_s')
TIMELINE_COLUMNS = ('t', 'flow', 'type', 'sent', 'received', 'loss_pct', 'delay_ms',
                    'delay_p95_ms', 'jitter_ms', 'kbps', 'retransmits', 'rtt_ms')
TRANSFER_COLUMNS = ('t', 'flow', 'bytes', 'seconds', 'mbps', 'retransmits', 'ok')
UPLINK_COLUMNS = ('t', 'uplink', 'state', 'bw_mbps', 'up_mbps', 'down_mbps')


def write_csv(path, columns, rows):
    with open(path, 'w', newline='') as handle:
        writer = csv.DictWriter(handle, fieldnames=columns, extrasaction='ignore', restval='')
        writer.writeheader()
        writer.writerows(rows)


def percentile(ordered, q):
    """q in 0..100 of an already sorted list, linear interpolation."""
    if not ordered:
        return None
    position = (len(ordered) - 1) * q / 100.0
    low = int(position)
    high = min(low + 1, len(ordered) - 1)
    return ordered[low] + (ordered[high] - ordered[low]) * (position - low)


def _fmt(value, digits=2):
    return '' if value is None else '%.*f' % (digits, value)


def _base(flow):
    return dict(flow=flow['name'], type=flow['type'], src=flow['src'], dst=flow['dst'],
                port=flow['port'])


def _read_log(path, fields):
    """Rows of integers from a udpflow log; the header line is returned apart."""
    header, rows = '', []
    try:
        with open(path) as handle:
            for line in handle:
                if line.startswith('#'):
                    header = line
                    continue
                parts = line.split(',')
                if len(parts) != fields:
                    continue                    # last line cut off by termination
                try:
                    rows.append(tuple(int(part) for part in parts))
                except ValueError:
                    continue
    except OSError:
        pass
    return header, rows


def analyse_udp(flow, tx_path, rx_path):
    """Loss, delay and jitter of a UDP flow from its two per-packet logs.

    Everything is attributed to the second in which a packet was SENT.
    Jitter is the mean absolute difference between the delays of consecutive
    received packets (the quantity RFC 3550 smooths into its jitter estimate).
    """
    header, sent = _read_log(tx_path, 2)
    _, arrivals = _read_log(rx_path, 4)
    t0 = None
    for token in header.split():
        if token.startswith('t0_mono_ns='):
            t0 = int(token.split('=')[1])
    if t0 is None:
        t0 = sent[0][1] if sent else 0

    first, duplicates, reordered, highest = {}, 0, 0, -1
    for seq, _tx, rx, _size in arrivals:
        if seq in first:
            duplicates += 1
            continue
        first[seq] = rx
        if seq < highest:
            reordered += 1
        else:
            highest = seq

    buckets = {}
    delays = []
    jitter_sum, jitter_n, previous = 0.0, 0, None
    for seq, tx in sent:
        second = int((tx - t0) // 1000000000)
        bucket = buckets.setdefault(second, dict(sent=0, delays=[], jitter=0.0, jitter_n=0))
        bucket['sent'] += 1
        rx = first.get(seq)
        if rx is None:
            continue
        delay = (rx - tx) / 1e6
        bucket['delays'].append(delay)
        delays.append(delay)
        if previous is not None:
            step = abs(delay - previous)
            bucket['jitter'] += step
            bucket['jitter_n'] += 1
            jitter_sum += step
            jitter_n += 1
        previous = delay

    rows = []
    for second in sorted(buckets):
        bucket = buckets[second]
        got = sorted(bucket['delays'])
        rows.append(dict(
            t=second, flow=flow['name'], type=flow['type'], sent=bucket['sent'],
            received=len(got), loss_pct=_fmt(100.0 * (bucket['sent'] - len(got)) / bucket['sent']),
            delay_ms=_fmt(sum(got) / len(got) if got else None),
            delay_p95_ms=_fmt(percentile(got, 95)),
            jitter_ms=_fmt(bucket['jitter'] / bucket['jitter_n'] if bucket['jitter_n'] else None, 3),
            kbps=_fmt(len(got) * flow['size'] * 8 / 1000.0, 1)))

    delays.sort()
    active = sum(end - begin for begin, end in flow.get('periods', []))
    summary = _base(flow)
    summary.update(
        active_s=_fmt(active, 1), sent=len(sent), received=len(delays),
        loss_pct=_fmt(100.0 * (len(sent) - len(delays)) / len(sent)) if sent else '',
        delay_ms=_fmt(sum(delays) / len(delays) if delays else None),
        delay_p50_ms=_fmt(percentile(delays, 50)), delay_p95_ms=_fmt(percentile(delays, 95)),
        delay_p99_ms=_fmt(percentile(delays, 99)), delay_max_ms=_fmt(delays[-1] if delays else None),
        jitter_ms=_fmt(jitter_sum / jitter_n if jitter_n else None, 3),
        reordered=reordered, duplicates=duplicates,
        kbps=_fmt(len(delays) * flow['size'] * 8 / 1000.0 / active, 1) if active else '')
    return summary, rows


def _read_iperf(path):
    try:
        with open(path) as handle:
            text = handle.read()
        return json.loads(text[text.index('{'):])
    except (OSError, ValueError):
        return None


def analyse_tcp(flow, runs):
    """Throughput and retransmissions of a TCP flow from its iperf3 reports.

    Timeline rows are placed at launch time plus the interval offset reported
    by iperf3; connection set-up (a few round trips) is not accounted for.
    Completion time of a web transfer is wall time from launch to exit.
    """
    per_second = {}
    transfers = []
    total_bytes, total_seconds, retransmits, failed = 0, 0.0, 0, 0
    for run in runs:
        report = _read_iperf(run['path'])
        intervals = report.get('intervals', []) if report else []
        run_bytes, run_seconds, run_retr = 0, 0.0, 0
        for interval in intervals:
            total = interval.get('sum', {})
            seconds = total.get('seconds', 0.0)
            if seconds <= 0:
                continue
            run_bytes += total.get('bytes', 0)
            run_seconds += seconds
            run_retr += total.get('retransmits', 0)
            slot = per_second.setdefault(int(run['t'] + total.get('start', 0.0)),
                                         dict(bytes=0, seconds=0.0, retransmits=0, rtt=[]))
            slot['bytes'] += total.get('bytes', 0)
            slot['seconds'] += seconds
            slot['retransmits'] += total.get('retransmits', 0)
            slot['rtt'].extend(stream['rtt'] / 1000.0 for stream in interval.get('streams', [])
                               if stream.get('rtt'))
        ok = bool(report) and 'error' not in report and not run['interrupted'] and run_bytes > 0
        if not ok and not run['interrupted']:
            failed += 1
        if ok and flow['type'] == 'bulk':
            # Totals of a complete long run: what the receiver got, not what
            # the sender wrote into its socket buffer. Not for web transfers:
            # iperf3 3.9 stops counting on the receiver as soon as the sender
            # is done, which on a short transfer misses a large part of it.
            received = report.get('end', {}).get('sum_received', {})
            if received.get('bytes') and received.get('seconds'):
                run_bytes, run_seconds = received['bytes'], received['seconds']
        wall = (run['t_end'] - run['t']) if run['t_end'] is not None else None
        if flow['type'] == 'web' and wall:
            # A short transfer is written into the socket buffer in a moment;
            # what counts is how long it took until it was done.
            run_seconds = wall
        total_bytes += run_bytes
        total_seconds += run_seconds
        retransmits += run_retr
        if flow['type'] == 'web':
            transfers.append(dict(
                t='%.2f' % run['t'], flow=flow['name'], bytes=run_bytes, seconds=_fmt(wall),
                mbps=_fmt(run_bytes * 8 / run_seconds / 1e6 if run_seconds else None),
                retransmits=run_retr, ok='yes' if ok else 'no', _wall=wall, _ok=ok))

    rows = []
    for second in sorted(per_second):
        slot = per_second[second]
        rows.append(dict(
            t=second, flow=flow['name'], type=flow['type'],
            kbps=_fmt(slot['bytes'] * 8 / 1000.0 / max(slot['seconds'], 1.0), 1),
            retransmits=slot['retransmits'],
            rtt_ms=_fmt(sum(slot['rtt']) / len(slot['rtt']) if slot['rtt'] else None)))

    summary = _base(flow)
    summary.update(active_s=_fmt(total_seconds, 1), retransmits=retransmits,
                   kbps=_fmt(total_bytes * 8 / 1000.0 / total_seconds, 1) if total_seconds else '')
    if flow['type'] == 'web':
        times = sorted(item['_wall'] for item in transfers if item['_ok'])
        summary.update(transfers=len(times), transfers_failed=len(transfers) - len(times),
                       transfer_s=_fmt(sum(times) / len(times) if times else None),
                       transfer_p95_s=_fmt(percentile(times, 95)))
    else:
        summary.update(transfers=len(runs) - failed, transfers_failed=failed)
    return summary, rows, transfers


def format_summary(results, where):
    lines = ['*** Results in %s' % where,
             '  %-14s %-5s %-4s %-4s  %s' % ('flow', 'type', 'src', 'dst', 'result')]
    for flow in results['flows']:
        if flow['type'] in ('voice', 'video'):
            text = ('sent %s, lost %s %%, delay %s ms (p95 %s, max %s), jitter %s ms, %s kb/s'
                    % (flow['sent'], flow['loss_pct'] or '-', flow['delay_ms'] or '-',
                       flow['delay_p95_ms'] or '-', flow['delay_max_ms'] or '-',
                       flow['jitter_ms'] or '-', flow['kbps'] or '-'))
            if flow['reordered']:
                text += ', %d out of order' % flow['reordered']
        elif flow['type'] == 'bulk':
            mbps = '%.2f' % (float(flow['kbps']) / 1000.0) if flow['kbps'] else '-'
            text = ('%s Mb/s over %s s of sending, %s retransmissions'
                    % (mbps, flow['active_s'] or '0', flow['retransmits']))
            if flow['transfers_failed']:
                text += ', %d run(s) failed' % flow['transfers_failed']
        else:
            text = ('%s transfers, %s failed, completion %s s (p95 %s s), %s retransmissions'
                    % (flow['transfers'], flow['transfers_failed'], flow['transfer_s'] or '-',
                       flow['transfer_p95_s'] or '-', flow['retransmits']))
        lines.append('  %-14s %-5s %-4s %-4s  %s'
                     % (flow['flow'], flow['type'], flow['src'], flow['dst'], text))
    return '\n'.join(lines)
