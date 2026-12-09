#!/usr/bin/env python3
"""Guided demonstration of the traffic generator, one step at a time.

    Windows:  double-click demo-generator.cmd     (Mininet runs in WSL)
    Linux:    python3 traffic/demo.py             (asks for sudo when needed)

Each step says what it is about to show and waits for a key: Enter runs it,
s skips it, q quits. Optional steps are skipped by Enter and run with r.

    1  the topology figure
    2  bring-up check of the three uplinks          topology/topo.py --test
    3  a scenario file, drawn as a timeline         traffic/scenarios/mixed.json
    4  a scenario played live                       traffic/scenarios/calibration.json
    5  its results: measured against configured delay, and the figure
    6  the reference scenario on static rules       docs/scenario-mixed-static.png
    7  optional: the reference scenario played live, a little over two minutes

Options:
    --auto          no waiting for keys (optional steps only with --all)
    --all           with --auto: run the optional steps too
    --no-open       do not open figures in the image viewer
    --distro NAME   Windows: the WSL distribution with Mininet (default: found
                    automatically)

Standard library only. Figures of new runs are drawn by traffic/plot.py, which
needs matplotlib in the Python that runs this script.
"""

import argparse
import csv
import importlib.util
import json
import os
import shutil
import subprocess
import sys
import textwrap

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import scenario as scn                                      # noqa: E402

WINDOWS = os.name == 'nt'
WIDTH = 96                      # columns used for text
BAR = 60                        # columns of a timeline
LIVE = 'calibration'            # scenario of step 4, results in results/demo
REFERENCE = 'mixed'             # scenario of steps 3, 6 and 7
ARGS = None
ENV = None


def say(text=''):
    print(text, flush=True)


def wrap(text, indent=' '):
    return textwrap.fill(text, WIDTH, initial_indent=indent, subsequent_indent=indent)


def rel(*parts):
    """Path below the repository, with forward slashes (also understood in WSL)."""
    return '/'.join(parts)


def local(path):
    return os.path.join(REPO, *path.split('/'))


class Quit(Exception):
    pass


def drop_typed_ahead():
    """Forget keys pressed while a step was running: they would answer the
    next prompt, and a stray Enter would start a step nobody asked for."""
    try:
        if not sys.stdin.isatty():
            return
        if WINDOWS:
            import msvcrt                                   # pylint: disable=import-error
            while msvcrt.kbhit():
                msvcrt.getwch()
        else:
            import termios
            termios.tcflush(sys.stdin, termios.TCIFLUSH)
    except (ImportError, OSError, ValueError):
        pass


def ask(prompt, keys):
    """One of the letters in keys, or '' for Enter and for anything else."""
    if ARGS.auto:
        return ''
    drop_typed_ahead()
    try:
        answer = input(prompt).strip().lower()[:1]
    except EOFError:
        say()
        return ''
    except KeyboardInterrupt:
        say()
        raise Quit()
    return answer if answer and answer in keys else ''


# ---------------------------------------------------------------------------
# Where Mininet runs
# ---------------------------------------------------------------------------
class Mininet:
    """Runs commands where Mininet is: in a WSL distribution on Windows, with
    sudo on Linux. Commands get the repository as their working directory."""

    def __init__(self, distro=None):
        self.prefix = None
        self.where = ''
        self.problem = ''
        if WINDOWS:
            self._find_wsl(distro)
        else:
            self._find_local()

    @property
    def available(self):
        return self.prefix is not None

    def _find_local(self):
        if not shutil.which('mn'):
            self.problem = 'Mininet (mn) is not installed on this machine'
            return
        root = hasattr(os, 'geteuid') and os.geteuid() == 0
        self.prefix = [] if root else ['sudo']
        self.where = 'this machine' + ('' if root else ', through sudo')

    def _find_wsl(self, wanted):
        try:
            listing = subprocess.run(['wsl.exe', '-l', '-q'], capture_output=True, timeout=60,
                                     stdin=subprocess.DEVNULL)
        except (OSError, subprocess.TimeoutExpired):
            self.problem = 'WSL is not available (wsl.exe did not answer)'
            return
        raw = listing.stdout
        text = raw.decode('utf-16-le', 'ignore') if b'\0' in raw else raw.decode('utf-8', 'ignore')
        distros = [line.strip() for line in text.splitlines() if line.strip()]
        if wanted:
            distros = [wanted]
        if not distros:
            self.problem = 'no WSL distribution is installed'
            return
        say(' looking for Mininet in WSL: %s' % ', '.join(distros))
        for name in distros:
            prefix = ['wsl.exe', '-d', name, '-u', 'root', '--']
            try:
                found = subprocess.run(prefix + ['mn', '--version'], capture_output=True,
                                       cwd=REPO, timeout=120, stdin=subprocess.DEVNULL)
            except (OSError, subprocess.TimeoutExpired):
                continue
            if found.returncode == 0:
                version = (found.stdout + found.stderr).decode('utf-8', 'ignore').split()
                self.prefix = prefix
                self.where = 'WSL distribution %s (Mininet %s)' % (name, (version or ['?'])[-1])
                return
        self.problem = 'no WSL distribution with Mininet among: %s' % ', '.join(distros)

    def run(self, command):
        """Exit code of the command; its output goes straight to the terminal."""
        say(' $ %s' % ' '.join(command))
        say()
        # sudo asks for its password on the terminal itself, not on stdin.
        process = subprocess.Popen(self.prefix + command, cwd=REPO, stdin=subprocess.DEVNULL)
        try:
            code = process.wait()
        except KeyboardInterrupt:
            say('\n interrupted - waiting for the topology to shut down ...')
            try:
                code = process.wait(timeout=30)
            except (subprocess.TimeoutExpired, KeyboardInterrupt):
                process.kill()
                code = 130
        say()
        return code


def topo(arguments):
    """Run topology/topo.py; if it fails, offer a clean-up and another try."""
    while True:
        code = ENV.run(['python3', 'topology/topo.py'] + arguments)
        if code == 0:
            return True
        say(' topology/topo.py ended with exit code %d.' % code)
        answer = ask(' [r] retry   [c] clean up after an interrupted run (mn -c), then retry'
                     '   [Enter] go on > ', 'rc')
        if answer == 'c':
            ENV.run(['mn', '-c'])
        elif answer != 'r':
            return False


def show(path):
    """Open a figure in the viewer of the system."""
    target = local(path)
    if not os.path.exists(target):
        say(' %s does not exist.' % path)
        return False
    if ARGS.no_open:
        say(' figure: %s' % path)
        return True
    say(' opening %s' % path)
    try:
        if WINDOWS:
            os.startfile(target)                            # pylint: disable=no-member
        elif sys.platform == 'darwin':
            subprocess.Popen(['open', target])
        else:
            subprocess.Popen(['xdg-open', target], stdout=subprocess.DEVNULL,
                             stderr=subprocess.DEVNULL)
    except OSError:
        say(' (no viewer could be started - open the file by hand)')
    return True


# ---------------------------------------------------------------------------
# A scenario file as text
# ---------------------------------------------------------------------------
def traffic_of(flow):
    if flow['type'] == 'web':
        return 'web: TCP transfers of %g kB' % (flow['bytes'] / 1000.0)
    if flow['type'] == 'bulk':
        if 'rate_mbps' in flow:
            return 'bulk: TCP at up to %g Mb/s' % flow['rate_mbps']
        return 'bulk: TCP as fast as the path allows'
    return '%s: UDP %g kb/s, %d-byte packets' % (flow['type'], flow['rate_kbps'], flow['size'])


def rhythm_of(flow, duration):
    whole = flow['start'] == 0 and flow['stop'] == duration
    span = 'all the time' if whole else '%g-%g s' % (flow['start'], flow['stop'])
    about = 'about ' if flow['random'] else ''
    if flow['type'] == 'web':
        # 'interval' is the pause between the end of a transfer and the next one.
        pauses = 'pauses of %s%g s%s' % (about, flow['interval'],
                                         ' (random)' if flow['random'] else '')
        return pauses if whole else '%s, %s' % (span, pauses)
    if 'on' in flow:
        return 'from %g s: %s%g s on, %g s off%s' % (
            flow['start'], about, flow['on'], flow['off'], ' (random)' if flow['random'] else '')
    return span


def table(rows, indent='  '):
    widths = [max(len(row[i]) for row in rows) for i in range(len(rows[0]))]
    for row in rows:
        say(indent + '   '.join(cell.ljust(width) for cell, width in zip(row, widths)).rstrip())


def timeline(scenario):
    """Every flow as a bar over time: # sending, - a web flow between transfers."""
    duration = scenario['duration']
    step = duration / BAR
    label = max(len(flow['name']) for flow in scenario['flows']) if scenario['flows'] else 6
    label = max(label, len('events'))

    ruler = [' '] * (BAR + 8)
    for column in range(0, BAR + 1, 10):
        text = '%.3g' % (column * step)
        ruler[column:column + len(text)] = text
    say('  %s  %s s' % (' ' * label, ''.join(ruler).rstrip()))

    for flow in scenario['flows']:
        periods = scn.active_periods(flow, scn.flow_rng(scenario, flow))
        mark = '-' if flow['type'] == 'web' else '#'
        cells = []
        for column in range(BAR):
            begin, end = column * step, (column + 1) * step
            active = any(a < end and b > begin for a, b in periods)
            cells.append(mark if active else '.')
        say('  %s  %s' % (flow['name'].ljust(label), ''.join(cells)))

    if scenario['events']:
        cells = ['.'] * BAR
        for event in scenario['events']:
            cells[min(BAR - 1, int(event['at'] / step))] = '^'
        say('  %s  %s' % ('events'.ljust(label), ''.join(cells)))


def event_text(event):
    options = ' '.join('%s=%s' % item for item in sorted(event.get('options', {}).items()))
    if event['do'] == 'uplink':
        return 'all traffic to uplink %s (static rules only)' % event['uplink']
    return ('%s uplink %s %s' % (event['do'], event['uplink'], options)).rstrip()


def describe(name):
    path = rel('traffic', 'scenarios', name + '.json')
    scenario = scn.load(local(path))
    say(' %s   (%g s, seed %d)' % (path, scenario['duration'], scenario['seed']))
    if scenario['description']:
        say(wrap(scenario['description']))
    say()
    rows = [('flow', 'from -> to', 'traffic', 'when')]
    for flow in scenario['flows']:
        rows.append((flow['name'], '%s -> %s' % (flow['src'], flow['dst']),
                     traffic_of(flow), rhythm_of(flow, scenario['duration'])))
    table(rows)
    say()
    timeline(scenario)
    if any(flow['type'] == 'web' for flow in scenario['flows']):
        say('  (# sending, - short transfers with pauses, . silent; one column is %.3g s)'
            % (scenario['duration'] / BAR))
    else:
        say('  (# sending, . silent; one column is %.3g s)' % (scenario['duration'] / BAR))
    if scenario['events']:
        say()
        say(' Events on the uplinks:')
        table([('%g s' % event['at'], event_text(event)) for event in scenario['events']],
              indent='   ')
    return scenario


# ---------------------------------------------------------------------------
# Results of a run
# ---------------------------------------------------------------------------
def read_csv(folder, name):
    with open(os.path.join(local(folder), name), newline='') as handle:
        return list(csv.DictReader(handle))


def pinned_windows(run):
    """[(uplink, begin, end)]: which uplink the static rules used, and when."""
    scenario = run['scenario']
    windows = [[run['primary'], 0.0]]
    for event in scenario['events']:
        if event['do'] != 'uplink':
            continue
        if event['at'] <= 0:
            windows = [[event['uplink'], 0.0]]
        elif event['uplink'] != windows[-1][0]:
            windows.append([event['uplink'], event['at']])
    ends = [begin for _name, begin in windows[1:]] + [scenario['duration']]
    return [(name, begin, end) for (name, begin), end in zip(windows, ends)]


def compare_with_uplinks(folder, run):
    """Measured one-way delay of the UDP flows against the configured delay of
    the uplink they were on. Only meaningful while the uplinks keep their
    default parameters, so not for scenarios that degrade or fail an uplink."""
    events = run['scenario']['events']
    if run.get('mode') != 'static' or not run.get('primary') \
            or any(event['do'] != 'uplink' for event in events):
        return
    rows = [row for row in read_csv(folder, 'timeline.csv')
            if row['type'] in ('voice', 'video') and row['delay_ms']]
    if not rows:
        return
    lines = [('uplink', 'seconds', 'configured delay', 'measured delay', 'packets', 'lost')]
    for name, begin, end in pinned_windows(run):
        # The second in which the traffic changes uplink mixes both of them.
        inside = [row for row in rows if begin + 1 <= float(row['t']) < end - 0.5]
        received = sum(int(row['received']) for row in inside)
        sent = sum(int(row['sent']) for row in inside)
        if not received:
            continue
        delay = sum(float(row['delay_ms']) * int(row['received']) for row in inside) / received
        params = run['uplinks'].get(name, {})
        configured = params.get('delay', '?')
        if params.get('jitter'):
            configured += ' +- %s' % params['jitter']
        lines.append((name, '%g-%g' % (begin, end), configured, '%.1f ms' % delay,
                      str(sent), str(sent - received)))
    if len(lines) > 1:
        say(' One-way delay of the UDP flows against the uplink they were on:')
        table(lines, indent='   ')
        say()


def results(folder):
    """Show what a run left in its folder and draw its figure."""
    run_file = os.path.join(local(folder), 'run.json')
    if not os.path.exists(run_file):
        say(' %s has no results yet - the run has not been made.' % folder)
        return False
    with open(run_file) as handle:
        run = json.load(handle)
    say(' %s: scenario %s, run of %s' % (folder, run['scenario']['name'], run.get('started', '?')))
    files = sorted(name for name in os.listdir(local(folder)) if name != 'report.png')
    say(' files: %s' % ', '.join(files))
    say()
    compare_with_uplinks(folder, run)

    if importlib.util.find_spec('matplotlib') is None:
        say(' matplotlib is not installed for this Python, so the figure is not drawn.')
        say(' Install it (pip install matplotlib) or run on any machine:')
        say('   python traffic/plot.py %s' % folder)
        return False
    say(' $ python traffic/plot.py %s' % folder)
    drawn = subprocess.run([sys.executable, os.path.join(HERE, 'plot.py'), local(folder)],
                           cwd=REPO, capture_output=True, text=True,
                           stdin=subprocess.DEVNULL)
    if drawn.returncode != 0:
        say(drawn.stdout + drawn.stderr)
        say(' The figure could not be drawn.')
        return False
    return show(rel(folder, 'report.png'))


# ---------------------------------------------------------------------------
# Steps
# ---------------------------------------------------------------------------
def step_topology():
    return show('docs/topology.png')


def step_bring_up():
    return topo(['--test'])


def step_scenario_file():
    describe(REFERENCE)
    return True


def step_live():
    describe(LIVE)
    say()
    return topo(['--static', '--scenario', rel('traffic', 'scenarios', LIVE + '.json'),
                 '--out', 'results/demo'])


def step_results():
    return results('results/demo')


def step_reference():
    say(' What to look for:')
    for line in (
            'seconds 10-24 and 60-70: a bulk transfer fills uplink A; voice and video wait in '
            'the same queue and their delay rises, although uplink B is idle',
            'seconds 30-50: uplink B is degraded and nobody notices, nothing uses it',
            'seconds 70-85: uplink A is degraded (100 ms, 5 % loss) and every flow suffers',
            'seconds 95-110: uplink A is down and everything is lost for 15 seconds, '
            'while uplinks B and C are up and unused'):
        say(textwrap.fill(line, WIDTH, initial_indent='  - ', subsequent_indent='    '))
    say()
    return show('docs/scenario-mixed-static.png')


def step_reference_live():
    ok = topo(['--static', '--scenario', rel('traffic', 'scenarios', REFERENCE + '.json'),
               '--out', 'results/demo-' + REFERENCE])
    return results('results/demo-' + REFERENCE) and ok


# title, what it shows, function, needs Mininet, optional
STEPS = (
    ('The topology',
     'Four LAN hosts on switch s1, the server srv on switch s2, and three parallel uplinks '
     'A, B and C between the switches, each with its own bandwidth and delay.',
     step_topology, False, False),
    ('Bring-up check of the three uplinks',
     'Starts the topology on static rules, without a controller, and checks every uplink in '
     'turn: reachability, round-trip time and TCP throughput against the configured values. '
     'Then it degrades an uplink, takes uplinks down and moves the traffic to one that is '
     'left. Takes about 45 seconds.',
     step_bring_up, True, False),
    ('A scenario file',
     'What the generator sends is written down in a scenario file: which host sends what to '
     'the server, from when to when and with which pauses, and what happens to the uplinks '
     'in the meantime. This is the reference scenario; nothing is started in this step.',
     step_scenario_file, False, False),
    ('A scenario played live',
     'One voice and one video flow from the hosts to the server, pinned to uplink A, then B, '
     'then C for ten seconds each. Takes about 45 seconds.',
     step_live, True, False),
    ('Results of that run',
     'Every packet is logged by the sender and by the receiver, so loss and one-way delay '
     'come from the packets themselves. If the generator measures correctly, the delay it '
     'reports is the delay configured on the uplink in use.',
     step_results, False, False),
    ('The reference scenario on static rules',
     'The scenario of step 3, recorded earlier with all traffic fixed on uplink A. This is '
     'what the controller will be compared with: the same file with the same seed gives the '
     'same traffic and the same uplink events.',
     step_reference, False, False),
    ('The reference scenario played live',
     'The same two-minute scenario now, on static rules, with a fresh figure at the end. '
     'Takes a little over two minutes.',
     step_reference_live, True, True),
)


def main():
    global ARGS, ENV                                        # pylint: disable=global-statement
    parser = argparse.ArgumentParser(description=__doc__.split('\n')[0])
    parser.add_argument('--auto', action='store_true', help='do not wait for keys')
    parser.add_argument('--all', action='store_true', help='with --auto: optional steps too')
    parser.add_argument('--no-open', action='store_true', help='do not open figures')
    parser.add_argument('--distro', help='Windows: WSL distribution with Mininet')
    ARGS = parser.parse_args()
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(errors='replace', line_buffering=True)
        except (AttributeError, ValueError):
            pass

    rule = '=' * WIDTH
    say(rule)
    say(' Traffic generator - guided demonstration')
    say(rule)
    say(' repository : %s' % REPO)
    ENV = Mininet(ARGS.distro)
    say(' Mininet    : %s' % (ENV.where if ENV.available else 'NOT AVAILABLE - ' + ENV.problem))
    if importlib.util.find_spec('matplotlib') is None:
        say(' figures    : matplotlib is missing, figures of new runs cannot be drawn')
    if not ENV.available:
        say(' Steps that start the topology are skipped; the others work.')

    outcome = []
    try:
        for number, (title, text, function, needs_mininet, optional) in enumerate(STEPS, 1):
            say()
            say(rule)
            say(' Step %d of %d   %s%s' % (number, len(STEPS), title,
                                           '   (optional)' if optional else ''))
            say(rule)
            say(wrap(text))
            say()
            if needs_mininet and not ENV.available:
                say(' Skipped: %s.' % ENV.problem)
                outcome.append((number, title, 'not available'))
                continue
            if ARGS.auto:
                run = ARGS.all or not optional
            elif optional:
                key = ask(' [r] run   [Enter] skip   [q] quit > ', 'rq')
                run = key == 'r'
            else:
                key = ask(' [Enter] run   [s] skip   [q] quit > ', 'sq')
                run = key != 's'
            if not ARGS.auto and key == 'q':
                raise Quit()
            if not run:
                outcome.append((number, title, 'skipped'))
                continue
            say()
            try:
                done = function()
            except KeyboardInterrupt:
                say('\n interrupted')
                done = False
            except (OSError, ValueError, KeyError) as exc:
                say(' Error: %s' % exc)
                done = False
            outcome.append((number, title, 'done' if done else 'FAILED'))
    except Quit:
        pass

    say()
    say(rule)
    for number, title, state in outcome:
        say(' %d  %-44s %s' % (number, title, state))
    say(rule)
    failed = any(state == 'FAILED' for _number, _title, state in outcome)
    if not ARGS.auto:
        try:
            input(' Press Enter to close. ')
        except (EOFError, KeyboardInterrupt):
            pass
    return 3 if failed else 0             # 1 is left to Python for a crash


if __name__ == '__main__':
    sys.exit(main())
