import fcntl
import os
import random
import signal
import struct
import termios
import time
import unittest
from unittest import mock

from swarmdeck.ui import term
from swarmdeck.ui.term import Decoder, Terminal

ESC = "\x1b"


def feed(data):
  if isinstance(data, str):
    data = data.encode("utf-8")
  return Decoder().feed(data)


def key(name):
  return ("key", name)


class DecoderTest(unittest.TestCase):
  def test_plain_keys(self):
    self.assertEqual(feed("jkq"), [key("j"), key("k"), key("q")])
    self.assertEqual(feed("G"), [key("G")])

  def test_enter_space_tab_backspace(self):
    self.assertEqual(feed("\r\n \t\x7f"),
                     [key("enter"), key("enter"), key("space"), key("tab"), key("backspace")])

  def test_ctrl_keys(self):
    self.assertEqual(feed("\x03\x0c"), [key("ctrl-c"), key("ctrl-l")])

  def test_arrows_csi_and_ss3(self):
    self.assertEqual(feed(ESC + "[A" + ESC + "[B" + ESC + "[C" + ESC + "[D"),
                     [key("up"), key("down"), key("right"), key("left")])
    self.assertEqual(feed(ESC + "OA" + ESC + "OB" + ESC + "OC" + ESC + "OD"),
                     [key("up"), key("down"), key("right"), key("left")])

  def test_arrow_with_modifier_params(self):
    self.assertEqual(feed(ESC + "[1;5A"), [key("up")])

  def test_home_end_page_delete(self):
    self.assertEqual(feed(ESC + "[H" + ESC + "[F"), [key("home"), key("end")])
    self.assertEqual(feed(ESC + "[1~" + ESC + "[4~" + ESC + "[7~" + ESC + "[8~"),
                     [key("home"), key("end"), key("home"), key("end")])
    self.assertEqual(feed(ESC + "[5~" + ESC + "[6~" + ESC + "[3~"),
                     [key("pgup"), key("pgdn"), key("delete")])
    self.assertEqual(feed(ESC + "[Z"), [key("btab")])

  def test_lone_escape_waits_for_the_timeout(self):
    d = Decoder()
    self.assertEqual(d.feed(ESC.encode()), [])
    self.assertTrue(d.pending())
    self.assertEqual(d.flush(), [key("esc")])
    self.assertFalse(d.pending())

  def test_sequence_split_across_reads(self):
    d = Decoder()
    self.assertEqual(d.feed(ESC.encode()), [])
    self.assertEqual(d.feed(b"[A"), [key("up")])
    self.assertEqual(d.feed(b"\x1b[<0;1"), [])
    self.assertTrue(d.pending())
    self.assertEqual(d.feed(b"0;5M"), [("click", 9, 4)])

  def test_flush_drops_a_partial_sequence(self):
    d = Decoder()
    d.feed(b"\x1b[<0;1")
    self.assertEqual(d.flush(), [])
    self.assertFalse(d.pending())
    self.assertEqual(d.feed(b"q"), [key("q")])

  def test_escape_then_key_in_one_read_is_alt(self):
    self.assertEqual(feed(ESC + "x"), [key("alt-x")])
    self.assertEqual(feed(ESC + ESC + "[A"), [key("esc"), key("up")])

  def test_sgr_click_is_zero_based(self):
    self.assertEqual(feed(ESC + "[<0;1;1M"), [("click", 0, 0)])
    self.assertEqual(feed(ESC + "[<0;62;28M"), [("click", 61, 27)])

  def test_release_motion_and_other_buttons_ignored(self):
    self.assertEqual(feed(ESC + "[<0;5;5m"), [])
    self.assertEqual(feed(ESC + "[<32;5;5M"), [])
    self.assertEqual(feed(ESC + "[<2;5;5M"), [])
    self.assertEqual(feed(ESC + "[<1;5;5M"), [])

  def test_a_click_with_a_modifier_says_so(self):
    for b in (4, 8, 16, 20):  # shift, alt, ctrl, ctrl and shift
      self.assertEqual(feed(ESC + "[<%d;3;2M" % b), [("click", 2, 1, "held")])

  def test_wheel(self):
    self.assertEqual(feed(ESC + "[<64;5;5M"), [("wheel", -1)])
    self.assertEqual(feed(ESC + "[<65;5;5M"), [("wheel", 1)])
    self.assertEqual(feed(ESC + "[<66;5;5M"), [])

  def test_mixed_chunk(self):
    got = feed("j" + ESC + "[<0;3;4M" + ESC + "[B" + "q")
    self.assertEqual(got, [key("j"), ("click", 2, 3), key("down"), key("q")])

  def test_utf8_split_across_reads(self):
    d = Decoder()
    raw = "\u00e9".encode("utf-8")
    self.assertEqual(d.feed(raw[:1]), [])
    self.assertEqual(d.feed(raw[1:]), [key("\u00e9")])

  def test_unknown_sequences_are_dropped(self):
    self.assertEqual(feed(ESC + "[99~q"), [key("q")])
    self.assertEqual(feed(ESC + "[?1;2cq"), [key("q")])
    self.assertEqual(feed(ESC + "[<9999;1;1Mq"), [key("q")])

  def test_random_bytes_never_raise(self):
    rnd = random.Random(7)
    d = Decoder()
    alphabet = b"\x1b[<;0123456789MmOAB~ jq\xc3\xa9\x00\xff"
    for _ in range(300):
      d.feed(bytes(rnd.choice(alphabet) for _ in range(rnd.randint(1, 12))))
      if rnd.random() < 0.3:
        d.flush()
    self.assertIsNotNone(d.feed(b"q"))


def lflag(fd):
  return termios.tcgetattr(fd)[3]


def drain(fd):
  out = b""
  os.set_blocking(fd, False)
  try:
    while True:
      b = os.read(fd, 65536)
      if not b:
        break
      out += b
  except (BlockingIOError, OSError):
    pass
  return out.decode("utf-8", "replace")


class TerminalTest(unittest.TestCase):
  def setUp(self):
    self.master, self.slave = os.openpty()
    self.addCleanup(os.close, self.master)
    self.addCleanup(os.close, self.slave)
    self.orig = termios.tcgetattr(self.slave)

  def assertRestored(self):
    def norm(a):  # macOS sets PENDIN (0x20000000) itself after a mode change
      return a[:3] + [a[3] & ~0x20000000] + a[4:]
    self.assertEqual(norm(termios.tcgetattr(self.slave)), norm(self.orig))

  def assertSequences(self, out):
    self.assertIn("\x1b[?1049h", out)
    self.assertIn("\x1b[?25l", out)
    self.assertIn("\x1b[?1006h", out)
    self.assertGreater(out.rindex("\x1b[?1049l"), out.rindex("\x1b[?1049h"))
    self.assertGreater(out.rindex("\x1b[?25h"), out.rindex("\x1b[?25l"))
    self.assertGreater(out.rindex("\x1b[?1006l"), out.rindex("\x1b[?1006h"))
    self.assertGreater(out.rindex("\x1b[?1000l"), out.rindex("\x1b[?1000h"))
    self.assertGreater(out.rindex("\x1b]8;;\x1b\\"), out.rindex("\x1b[?1049h"))  # no open hyperlink

  def test_raw_inside_and_restored_after(self):
    with Terminal(self.slave, self.slave):
      self.assertEqual(lflag(self.slave) & (termios.ICANON | termios.ECHO | termios.ISIG), 0)
    self.assertRestored()
    self.assertSequences(drain(self.master))

  def test_restored_after_an_exception(self):
    with self.assertRaises(RuntimeError):
      with Terminal(self.slave, self.slave):
        raise RuntimeError("boom")
    self.assertRestored()
    self.assertSequences(drain(self.master))

  def test_restored_on_sigterm(self):
    before = signal.getsignal(signal.SIGTERM)
    with self.assertRaises(SystemExit) as cm:
      with Terminal(self.slave, self.slave):
        os.kill(os.getpid(), signal.SIGTERM)
        time.sleep(1)
    self.assertEqual(cm.exception.code, 128 + signal.SIGTERM)
    self.assertRestored()
    self.assertSequences(drain(self.master))
    self.assertEqual(signal.getsignal(signal.SIGTERM), before)

  def test_restored_on_sighup(self):
    with self.assertRaises(SystemExit) as cm:
      with Terminal(self.slave, self.slave):
        os.kill(os.getpid(), signal.SIGHUP)
        time.sleep(1)
    self.assertEqual(cm.exception.code, 128 + signal.SIGHUP)
    self.assertRestored()
    self.assertSequences(drain(self.master))

  def test_signal_handlers_restored(self):
    before = {s: signal.getsignal(s) for s in (signal.SIGTERM, signal.SIGHUP, signal.SIGWINCH)}
    with Terminal(self.slave, self.slave):
      pass
    after = {s: signal.getsignal(s) for s in before}
    self.assertEqual(before, after)

  def test_leave_is_idempotent(self):
    t = Terminal(self.slave, self.slave)
    t.enter()
    t.leave()
    drain(self.master)
    t.leave()
    self.assertEqual(drain(self.master), "")
    self.assertRestored()

  def test_leave_survives_a_dead_output(self):
    r, w = os.pipe()
    os.close(r)  # writes fail with EPIPE
    t = Terminal(self.slave, self.slave)
    prev = signal.signal(signal.SIGPIPE, signal.SIG_IGN)
    try:
      t.enter()
      t.fd_out = w
      t.leave()
    finally:
      signal.signal(signal.SIGPIPE, prev)
      os.close(w)
    self.assertRestored()

  def test_a_signal_during_the_leave_write_still_restores_the_terminal(self):
    for sig in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
      t = Terminal(self.slave, self.slave)
      t.enter()
      real = t.write

      def write(data, deadline=None, real=real, sig=sig):
        os.kill(os.getpid(), sig)
        time.sleep(0.05)  # let a handler run, if one is still installed
        real(data, deadline)
      t.write = write
      t.leave()  # must not raise SystemExit or KeyboardInterrupt
      self.assertRestored()
      self.assertIn("\x1b[?1049l", drain(self.master))

  def test_leave_restores_the_signal_handlers_it_silenced(self):
    sigs = (signal.SIGTERM, signal.SIGHUP, signal.SIGINT, signal.SIGTSTP, signal.SIGWINCH)
    before = {s: signal.getsignal(s) for s in sigs}
    with Terminal(self.slave, self.slave):
      pass
    self.assertEqual({s: signal.getsignal(s) for s in sigs}, before)

  def test_sigint_is_routed_to_die_and_sigtstp_is_ignored_while_active(self):
    with Terminal(self.slave, self.slave) as t:
      self.assertEqual(signal.getsignal(signal.SIGINT), t._die)
      self.assertEqual(signal.getsignal(signal.SIGTSTP), signal.SIG_IGN)

  def test_a_stalled_output_cannot_hold_leave_up(self):
    r, w = os.pipe()
    self.addCleanup(os.close, r)
    self.addCleanup(os.close, w)
    os.set_blocking(w, False)
    try:
      while True:
        os.write(w, b"x" * 65536)
    except BlockingIOError:
      pass
    t = Terminal(self.slave, self.slave)
    t.enter()
    t.fd_out = w
    t0 = time.monotonic()
    t.leave()
    self.assertLess(time.monotonic() - t0, 1.0)
    self.assertRestored()

  def test_write_with_a_deadline_gives_up_on_a_stalled_reader(self):
    r, w = os.pipe()
    self.addCleanup(os.close, r)
    self.addCleanup(os.close, w)
    os.set_blocking(w, False)
    try:
      while True:
        os.write(w, b"x" * 65536)
    except BlockingIOError:
      pass
    t = Terminal(self.slave, self.slave)
    t.fd_out = w
    t0 = time.monotonic()
    with self.assertRaises(OSError):
      t.write("abc", deadline=0.2)
    self.assertLess(time.monotonic() - t0, 1.0)

  def test_write_with_a_deadline_writes_normally(self):
    t = Terminal(self.slave, self.slave)
    t.write("hello", deadline=0.5)
    self.assertEqual(drain(self.master), "hello")

  def test_size_from_the_tty(self):
    fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack("HHHH", 28, 62, 0, 0))
    t = Terminal(self.slave, self.slave)
    self.assertEqual(t.size(), (62, 28))

  def test_size_falls_back_when_the_tty_reports_zero(self):
    fcntl.ioctl(self.master, termios.TIOCSWINSZ, struct.pack("HHHH", 0, 0, 0, 0))
    cols, rows = Terminal(self.slave, self.slave).size()
    self.assertGreaterEqual(cols, 1)
    self.assertGreaterEqual(rows, 1)

  def test_wait_decodes_input(self):
    with Terminal(self.slave, self.slave) as t:
      os.write(self.master, b"j\x1b[B")
      self.assertEqual(t.wait(1), [key("j"), key("down")])

  def test_wait_times_out_empty(self):
    with Terminal(self.slave, self.slave) as t:
      t0 = time.monotonic()
      self.assertEqual(t.wait(0.05), [])
      self.assertLess(time.monotonic() - t0, 0.5)

  def test_lone_escape_arrives_after_the_short_timeout(self):
    with Terminal(self.slave, self.slave) as t:
      os.write(self.master, b"\x1b")
      t0 = time.monotonic()
      got = []
      while not got and time.monotonic() - t0 < 2:
        got = t.wait(1)
      self.assertEqual(got, [key("esc")])
      self.assertLess(time.monotonic() - t0, term.ESC_S + 0.5)

  def test_a_split_arrow_is_not_an_escape(self):
    self.assertGreater(term.ESC_S, 0.1)  # an ssh hop can put 100 ms between the bytes
    # a longer limit here, so a slow machine cannot overrun it
    with mock.patch.object(term, "ESC_S", 10), Terminal(self.slave, self.slave) as t:
      os.write(self.master, b"\x1b")
      self.assertEqual(t.wait(0.1), [])
      self.assertEqual(t.wait(0.1), [])
      os.write(self.master, b"[A")
      self.assertEqual(t.wait(1), [key("up")])

  def test_sigwinch_wakes_wait(self):
    with Terminal(self.slave, self.slave) as t:
      os.kill(os.getpid(), signal.SIGWINCH)
      t0 = time.monotonic()
      self.assertEqual(t.wait(5), [("resize",)])
      self.assertLess(time.monotonic() - t0, 1)

  def test_eof_when_the_other_side_hangs_up(self):
    m, s = os.openpty()
    try:
      with Terminal(s, s) as t:
        os.close(m)
        m = None
        self.assertEqual(t.wait(2), [("eof",)])
    finally:
      if m is not None:
        os.close(m)
      os.close(s)

  def test_write_survives_partial_writes(self):
    big = "x" * 300000
    with Terminal(self.slave, self.slave) as t:
      import threading
      got = []
      stop = threading.Event()

      def reader():
        os.set_blocking(self.master, False)
        while not stop.is_set():
          try:
            b = os.read(self.master, 65536)
            got.append(len(b))
          except (BlockingIOError, OSError):
            time.sleep(0.001)
      th = threading.Thread(target=reader)
      th.start()
      t.write(big)
      time.sleep(0.2)
      stop.set()
      th.join()
    self.assertGreaterEqual(sum(got), len(big))


if __name__ == "__main__":
  unittest.main()
