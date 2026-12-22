"""The environment a run of the runtime gets: the caller's without any of the runtime's own switches (NDS_*),
then exactly the ones given. A switch left set in a shell (NDS_INTERP=1, NDS_CHECK, NDS_REPLAY, NDS_PROFILE) must
not turn a run of the recompiled code into an interpreted one, or a test into another test."""
import os


def clean(**env):
    out = {k: v for k, v in os.environ.items() if not k.upper().startswith("NDS_")}
    out.update({k: str(v) for k, v in env.items()})
    return out


def facts(text):
    """What a headless run says it did (arm_check_report): mode, native entries, interpreted instructions, and
    for a checked run the calls compared and how many differed (None where it did not say)."""
    f = {"mode": None, "native": None, "interpreted": None, "checked": None, "differ": None}
    for line in text.splitlines():
        if line.startswith("mode: "):
            f["mode"] = line.split()[1]
        elif line.startswith("native entries: "):
            f["native"] = int(line.split()[2])
        elif line.startswith("interpreted: "):
            f["interpreted"] = int(line.split()[1])
        elif line.startswith("checked: "):
            w = line.replace(",", "").split()
            f["checked"], f["differ"] = int(w[5]) + int(w[7]), int(w[7])   # (compared: alike + different)
    return f
