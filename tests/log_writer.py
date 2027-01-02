"""The thread that writes the log's lines while the game goes on (platform/switch/log_writer.h): tests/log_writer.cpp, as it is
and under ThreadSanitizer, and that faults put in on purpose are seen. Linux or WSL, g++."""
import concurrent.futures
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FAULTS = [("what was given last is not written", "            if (given_ == taken_) break;", "            if (given_ == taken_ || !on_) break;"),
          ("taken before it is written", "            l.unlock();\n            out(to_, from, to);                     // (nobody writes over it: it is not taken yet)\n            l.lock();\n            if (left_) return;                      // (not all of it, it may be: the other file has the rest)\n            taken_ = to;",
           "            out(to_, from, to);\n            taken_ = to;"),
          ("a thread left in a write goes on in the first file", "            if (file == to_ && left_) return; ", "            if (false) return; ", "            if (left_) return; ", ""),
          ("no lock for the room", "        if (!l) return on_ ? lose(line, n) : after(line, n); // (one that broke down as it gave a line never lets go)\n",
           "        l.unlock(); std::mutex own; l = std::unique_lock<std::mutex>(own);\n"),
          ("several lines lost at once counted as one", "(unsigned)std::count(line, line + n, '\\n') + (n && line[n - 1] != '\\n')", "(line && n)")]


def run(d, name, header, tsan):
    os.makedirs(os.path.join(d, name, "platform", "switch"))
    os.makedirs(os.path.join(d, name, "tests"))
    with open(os.path.join(d, name, "platform", "switch", "log_writer.h"), "w", encoding="utf-8") as f:
        f.write(header)
    src, exe = os.path.join(d, name, "tests", "log_writer.cpp"), os.path.join(d, name, "log")
    with open(os.path.join(ROOT, "tests", "log_writer.cpp"), encoding="utf-8") as f, open(src, "w", encoding="utf-8") as g:
        g.write(f.read())
    subprocess.run(["g++", "-std=gnu++20", "-O1", "-g", "-Wall", "-Wextra", "-pthread"] + (["-fsanitize=thread"] if tsan else []) + [src, "-o", exe], check=True)
    p = subprocess.run((["setarch", "-R"] if tsan else []) + [exe], capture_output=True, text=True, timeout=100)
    return p.returncode, p.stdout + p.stderr


def main():
    with open(os.path.join(ROOT, "platform", "switch", "log_writer.h"), encoding="utf-8") as f:
        header = f.read()
    bad = 0
    with tempfile.TemporaryDirectory() as d, concurrent.futures.ThreadPoolExecutor(3) as pool:
        plain = [pool.submit(run, d, "plain%d" % t, header, t) for t in (False, True)]
        faults = []
        for k, (what, *pairs) in enumerate(FAULTS):
            other = header
            for right, wrong in zip(pairs[::2], pairs[1::2]):
                assert other.count(right) == 1, what
                other = other.replace(right, wrong)
            faults.append((what, pool.submit(run, d, "fault%d" % k, other, True)))
        for r in plain:
            code, said = r.result()
            print(said.strip()[-1500:])
            bad += code != 0 or "ThreadSanitizer" in said
        for what, r in faults:
            code, said = r.result()
            if not code or "FATAL" in said:
                bad += 1
                print("FAILED: not seen: " + what)
    print("cases: %d run, %d failed" % (2 + len(FAULTS), bad))
    sys.exit(bad != 0)


if __name__ == "__main__":
    main()
