"""Regression for the Q8 provisioning readiness timer decision logic.

``bianbu-agent-memory-embedding-probe.timer`` fires the probe unit every 30 s
(``OnCalendar=*-*-* *:*:00,30``).  The probe never provisions anything itself:
it inspects the provisioner unit and, only when the Gateway Embed catalog
contains the Q8 row, schedules one ``systemctl start --no-block``.

The contract the tests rely on:

* ``unit_state()`` returns the ``systemctl show`` properties the timer decides
  on: ActiveState, SubState, Result, ExecMainStatus and
  ExecMainExitTimestampMonotonic (the last two are compared numerically).
* ``gateway_ready()`` is the HTTP gate.  It is read-only and must be false when
  the Embed catalog has no Q8 row, because provisioning would only exit 1 then.
* ``start_provision()`` queues the provisioner (``--no-block``: the start job
  must not block the next tick) and ``stop_timer()`` disables the readiness
  timer.
* ``retry_ready(state)`` decides whether a 76 (work after readiness,
  recoverable) failure may be retried: five minutes after the failed execution
  and at most three queued retries, after which it raises ``RetryExhausted``.
  The ``/run`` state keeps the counter and the exit timestamp of the execution
  a queued retry belongs to, so a tick that still observes that same failed
  execution (the start job has been queued but systemd has not moved the unit
  to activating yet) neither queues it again nor stops the timer.  A reboot
  clears the state.
* ``note_retry(state)`` persists the counter and the failure's exit timestamp
  and is called only after ``start_provision()`` succeeded, so a failed submit
  does not consume a retry.
* ``tick()`` reads the unit state, applies the retry policy, then the HTTP gate.
  Successful verification and permanent failures stop the timer; a 75
  (readiness) failure leaves the next 30 s round free to try again.
"""

import contextlib
import io
import runpy
import subprocess
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / 'packaging/bianbu-agent-memory-embedding-probe'
PROBE = runpy.run_path(str(SCRIPT))

PROVISION_UNIT = PROBE['PROVISION']
TIMER_UNIT = PROBE['PROBE_TIMER']
PROVISIONER = PROBE['PROVISIONER']
REQUIRED_PROPERTIES = (
    'ActiveState',
    'SubState',
    'Result',
    'ExecMainStatus',
    'ExecMainExitTimestampMonotonic',
)


def now_us():
    return time.monotonic_ns() // 1000


def systemd_show(active='inactive', sub='dead', result='success', code='1',
                 status='0', exit_us=0):
    rows = (
        ('ActiveState', active),
        ('SubState', sub),
        ('Result', result),
        ('ExecMainCode', code),
        ('ExecMainStatus', status),
        ('ExecMainExitTimestampMonotonic', exit_us),
    )
    return ''.join(f'{key}={value}\n' for key, value in rows)


def retry_state(exit_us, status='76'):
    return {
        'ActiveState': 'failed',
        'SubState': 'failed',
        'Result': 'exit-code',
        'ExecMainCode': '1',
        'ExecMainStatus': status,
        'ExecMainExitTimestampMonotonic': str(exit_us),
    }


class ProbeTestCase(unittest.TestCase):
    """Run the packaged probe against a fake systemd and provisioner."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        # The packaged unit gets /run/bianbu-agent-memory-embedding-probe from
        # RuntimeDirectory=; point the counter at a private directory instead.
        self.state = self.folder / 'retries'
        self.show = systemd_show()
        self.check_rc = 0
        self.run_error = None
        self.fail_command = None
        self.commands = []
        self.output = io.StringIO()

        def run(command, **kwargs):
            self.commands.append((list(command), kwargs))
            if self.run_error is not None and (
                self.fail_command is None or command[0] == self.fail_command
            ):
                raise self.run_error
            if command[0] == 'systemctl':
                stdout = self.show if 'show' in command else ''
                return subprocess.CompletedProcess(list(command), 0, stdout=stdout, stderr='')
            return subprocess.CompletedProcess(list(command), self.check_rc, stdout='', stderr='')

        for manager in (
            patch.object(subprocess, 'run', side_effect=run),
            # runpy.run_path returns a copy of the module namespace; the
            # functions still look up STATE in their own globals dict.
            patch.dict(PROBE['tick'].__globals__, {'STATE': self.state}),
        ):
            manager.start()
            self.addCleanup(manager.stop)

    def quietly(self, function, *args):
        with contextlib.redirect_stdout(self.output):
            return function(*args)

    def tick(self):
        return self.quietly(PROBE['tick'])

    def main(self):
        return self.quietly(PROBE['main'])

    def systemctl_calls(self):
        return [command for command, _ in self.commands if command[0] == 'systemctl']

    def actions(self):
        """Ordered start/stop requests, ignoring the read-only show call."""
        return [command[2] for command in self.systemctl_calls()
                if command[2] in ('start', 'stop')]

    def starts(self):
        return [command for command in self.systemctl_calls() if command[2] == 'start']

    def stops(self):
        return [command for command in self.systemctl_calls() if command[2] == 'stop']

    def provisioner_runs(self):
        return [command for command, _ in self.commands if command[0] == PROVISIONER]


class UnitStateTest(ProbeTestCase):
    def test_returns_the_properties_the_timer_decides_on(self):
        self.show = systemd_show(active='failed', sub='failed', result='exit-code',
                                 code='1', status='76', exit_us=987654321)
        state = PROBE['unit_state']()

        self.assertEqual(state['ActiveState'], 'failed')
        self.assertEqual(state['SubState'], 'failed')
        self.assertEqual(state['Result'], 'exit-code')
        self.assertEqual(int(state['ExecMainStatus']), 76)
        self.assertEqual(int(state['ExecMainExitTimestampMonotonic']), 987654321)
        self.assertLessEqual(set(REQUIRED_PROPERTIES), set(state))

        command, kwargs = self.commands[0]
        self.assertEqual(command[0], 'systemctl')
        self.assertIn('show', command)
        self.assertIn(PROVISION_UNIT, command)
        for prop in REQUIRED_PROPERTIES:
            self.assertIn('--property=' + prop, command)
        self.assertLessEqual(kwargs.get('timeout', 0), 5)


class GatewayReadyTest(ProbeTestCase):
    def test_ready_when_the_read_only_check_accepts_the_q8_catalog_row(self):
        self.check_rc = 0
        self.assertTrue(PROBE['gateway_ready']())

        command, kwargs = self.commands[0]
        self.assertEqual(command[0], PROVISIONER)
        self.assertIn('--check', command)
        self.assertNotIn('--managed', command)
        self.assertEqual(kwargs.get('user'), 'bianbu-memory')
        self.assertEqual(kwargs.get('group'), 'bianbu-agent')
        self.assertLessEqual(kwargs.get('timeout', 0), 5)
        self.assertEqual(self.actions(), [])

    def test_not_ready_when_the_catalog_has_no_q8_row(self):
        # ``provision --check`` exits 1 when the Embed listing has no Q8 entry.
        self.check_rc = 1
        self.assertFalse(PROBE['gateway_ready']())
        self.assertEqual(self.actions(), [])

    def test_not_ready_when_the_gateway_is_unreachable_or_skipped(self):
        # 75: temporary HTTP failure; 77: the Gateway system unit is absent.
        for code in (75, 77):
            with self.subTest(code=code):
                self.check_rc = code
                self.assertFalse(PROBE['gateway_ready']())

    def test_not_ready_when_the_check_times_out(self):
        self.run_error = subprocess.TimeoutExpired([PROVISIONER, '--check'], 5)
        self.fail_command = PROVISIONER
        self.assertFalse(PROBE['gateway_ready']())
        self.assertEqual(self.actions(), [])


class RetryPolicyTest(ProbeTestCase):
    def test_first_recoverable_failure_waits_for_the_backoff(self):
        self.assertFalse(PROBE['retry_ready'](retry_state(now_us() - 30_000_000)))

    def test_retry_is_allowed_once_five_minutes_elapsed(self):
        self.assertTrue(PROBE['retry_ready'](retry_state(now_us() - 300_500_000)))

    def test_just_under_five_minutes_is_not_enough(self):
        self.assertFalse(PROBE['retry_ready'](retry_state(now_us() - 299_500_000)))

    def test_a_unit_that_never_exited_is_not_retryable(self):
        self.assertFalse(PROBE['retry_ready'](retry_state(0)))

    def test_three_queued_retries_exhaust_the_policy(self):
        for offset in (900_000_000, 600_000_000, 300_000_000):
            self.quietly(PROBE['note_retry'], retry_state(now_us() - offset))
        with self.assertRaises(PROBE['RetryExhausted']):
            PROBE['retry_ready'](retry_state(now_us() - 30_000_000))

    def test_retry_ready_only_reads_the_counter(self):
        self.assertTrue(PROBE['retry_ready'](retry_state(now_us() - 600_000_000)))
        self.assertFalse(self.state.exists())

    def test_note_retry_counts_queued_retries(self):
        self.quietly(PROBE['note_retry'], retry_state(now_us() - 900_000_000))
        self.assertEqual(self.state.read_text(encoding='ascii').split()[0], '1')
        self.quietly(PROBE['note_retry'], retry_state(now_us() - 600_000_000))
        self.assertEqual(self.state.read_text(encoding='ascii').split()[0], '2')


class TickTest(ProbeTestCase):
    def test_successful_verification_stops_the_timer(self):
        self.show = systemd_show(active='active', sub='exited', result='success', status='0')
        self.assertIsNone(self.tick())
        self.assertEqual(self.actions(), ['stop'])
        self.assertEqual(self.stops()[0][0], 'systemctl')
        self.assertIn(TIMER_UNIT, self.stops()[0])
        self.assertEqual(self.provisioner_runs(), [])
        self.assertEqual(self.starts(), [])

    def test_permanent_failure_stops_the_timer(self):
        self.show = systemd_show(active='failed', sub='failed', result='exit-code', status='1')
        self.tick()
        self.assertEqual(self.actions(), ['stop'])
        self.assertIn(TIMER_UNIT, self.stops()[0])
        self.assertEqual(self.starts(), [])
        self.assertEqual(self.provisioner_runs(), [])

    def test_runtime_limit_is_a_failure_not_a_readiness_retry(self):
        # RuntimeMaxSec=45min killing the provisioner must not read as 75.
        self.show = systemd_show(active='failed', sub='failed', result='timeout',
                                 code='1', status='0')
        self.tick()
        self.assertEqual(self.actions(), ['stop'])
        self.assertEqual(self.starts(), [])

    def test_signal_death_is_not_mistaken_for_a_retryable_status(self):
        # CLD_KILLED is 2; a numeric 75 from a signal is not the provisioner's.
        self.show = systemd_show(active='failed', sub='failed', result='signal',
                                 code='2', status='75')
        self.tick()
        self.assertEqual(self.actions(), ['stop'])
        self.assertEqual(self.starts(), [])

    def test_missing_gateway_unit_stops_the_timer(self):
        # The provisioner's 77 skip has nothing left to wait for.
        self.show = systemd_show(active='failed', sub='failed', result='exit-code', status='77')
        self.tick()
        self.assertEqual(self.actions(), ['stop'])
        self.assertEqual(self.starts(), [])

    def test_running_or_queued_provisioning_is_not_started_twice(self):
        # active/exited is the verified-success terminal state (covered above),
        # so only genuinely busy states belong in this loop.
        for active, sub in (('active', 'running'), ('activating', 'start'),
                            ('deactivating', 'stop'), ('reloading', 'reload')):
            with self.subTest(active=active, sub=sub):
                self.show = systemd_show(active=active, sub=sub, result='success', status='0')
                self.commands.clear()
                self.tick()
                self.assertEqual(self.actions(), [])
                self.assertEqual(self.provisioner_runs(), [])
                self.assertFalse(self.state.exists())

    def test_never_run_unit_starts_when_gateway_lists_q8(self):
        self.show = systemd_show()
        self.assertIsNone(self.tick())
        self.assertEqual(self.actions(), ['start'])
        self.assertEqual(len(self.provisioner_runs()), 1)
        self.assertIn(PROVISION_UNIT, self.starts()[0])
        self.assertIn('--no-block', self.starts()[0])
        self.assertFalse(self.state.exists())
        self.assertEqual(self.stops(), [])

    def test_gateway_without_q8_row_defers_until_a_later_round(self):
        # A 200 listing that has no Q8 row is not ready: provisioning would
        # exit 1 and the timer would stop for no reason.
        self.show = systemd_show()
        self.check_rc = 1
        self.tick()
        self.assertEqual(self.actions(), [])
        self.assertEqual(len(self.provisioner_runs()), 1)
        self.assertFalse(self.state.exists())

    def test_readiness_failure_allows_the_next_round_without_a_retry(self):
        self.show = systemd_show(active='failed', sub='failed', result='exit-code',
                                 status='75', exit_us=now_us() - 1_000_000)
        self.check_rc = 0
        self.tick()
        self.assertEqual(self.actions(), ['start'])
        self.assertIn('--no-block', self.starts()[0])
        self.assertFalse(self.state.exists())
        self.assertEqual(self.stops(), [])

    def test_readiness_failure_waits_while_the_gateway_is_unready(self):
        self.show = systemd_show(active='failed', sub='failed', result='exit-code',
                                 status='75', exit_us=now_us() - 1_000_000)
        self.check_rc = 1
        self.tick()
        self.assertEqual(self.actions(), [])
        self.assertEqual(len(self.provisioner_runs()), 1)
        self.assertFalse(self.state.exists())

    def test_recoverable_failure_waits_before_touching_the_gateway(self):
        self.show = systemd_show(active='failed', sub='failed', result='exit-code',
                                 status='76', exit_us=now_us() - 30_000_000)
        self.tick()
        self.assertEqual(self.actions(), [])
        self.assertEqual(self.provisioner_runs(), [])
        self.assertFalse(self.state.exists())

    def test_recoverable_failure_retries_once_backoff_elapsed(self):
        self.show = systemd_show(active='failed', sub='failed', result='exit-code',
                                 status='76', exit_us=now_us() - 600_000_000)
        self.tick()
        self.assertEqual(self.actions(), ['start'])
        self.assertIn('--no-block', self.starts()[0])
        self.assertTrue(self.state.exists())
        self.assertEqual(self.state.read_text(encoding='ascii').split()[0], '1')
        self.assertEqual(self.stops(), [])

    def test_recoverable_failure_records_nothing_when_gateway_not_ready(self):
        self.show = systemd_show(active='failed', sub='failed', result='exit-code',
                                 status='76', exit_us=now_us() - 600_000_000)
        self.check_rc = 1
        self.tick()
        self.assertEqual(self.actions(), [])
        self.assertEqual(len(self.provisioner_runs()), 1)
        self.assertFalse(self.state.exists())

    def test_exhausted_retries_stop_the_timer(self):
        for offset in (900_000_000, 600_000_000, 300_000_000):
            self.quietly(PROBE['note_retry'], retry_state(now_us() - offset))
        # A new execution failure arrives after the third retry was queued.
        self.show = systemd_show(active='failed', sub='failed', result='exit-code',
                                 status='76', exit_us=now_us() - 270_000_000)
        self.tick()
        self.assertEqual(self.actions(), ['stop'])
        self.assertIn(TIMER_UNIT, self.stops()[0])
        self.assertEqual(self.starts(), [])
        self.assertEqual(self.provisioner_runs(), [])

    def test_a_stale_failed_execution_does_not_consume_another_retry(self):
        # ``start_provision`` only queues the start job.  A tick can still see
        # the same failed execution before systemd moves the unit to
        # activating; that snapshot must neither burn a fourth retry nor stop
        # the timer while the queued retry is still to run.
        for index, offset in enumerate((900_000_000, 600_000_000, 300_000_000), 1):
            self.show = systemd_show(active='failed', sub='failed', result='exit-code',
                                     status='76', exit_us=now_us() - offset)
            self.commands.clear()
            self.tick()
            self.assertEqual(self.actions(), ['start'])
            self.assertEqual(self.state.read_text(encoding='ascii').split()[0], str(index))

        self.commands.clear()
        self.tick()  # same ExecMainExitTimestampMonotonic, retry already queued
        self.assertEqual(self.stops(), [])
        self.assertEqual(self.state.read_text(encoding='ascii').split()[0], '3')

        # Only a genuinely new execution failure exhausts the retry budget.
        self.show = systemd_show(active='failed', sub='failed', result='exit-code',
                                 status='76', exit_us=now_us() - 270_000_000)
        self.commands.clear()
        self.tick()
        self.assertEqual(self.actions(), ['stop'])


class MainTest(ProbeTestCase):
    def test_a_healthy_tick_returns_zero(self):
        self.show = systemd_show(active='active', sub='exited', result='success', status='0')
        self.assertEqual(self.main(), 0)

    def test_systemctl_failure_is_reported_instead_of_raising(self):
        self.run_error = subprocess.CalledProcessError(1, ['systemctl'])
        self.assertEqual(self.main(), 1)
        self.assertIn('cannot schedule provisioning', self.output.getvalue())

    def test_missing_provisioner_is_reported_instead_of_raising(self):
        self.show = systemd_show()
        self.run_error = FileNotFoundError(PROVISIONER)
        self.fail_command = PROVISIONER
        self.assertEqual(self.main(), 1)
        self.assertIn('cannot schedule provisioning', self.output.getvalue())


if __name__ == '__main__':
    unittest.main()
