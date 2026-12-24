#!/usr/bin/env python3
"""Record a narrated walkthrough of the deployed app as one MP4.

  1. Narration: each step's text becomes an audio clip with macOS `say`.
  2. Recording: Playwright drives Chromium at 1280x720 through the steps.
     Each step lasts at least as long as its narration.
  3. Mixing: each clip is placed at the moment its step started, and ffmpeg
     joins the narration and the video into one MP4.

The narration quotes real numbers from the app, so the database must start
empty: run `python -m propclean.db reset --yes` first. The script checks.

Usage (from the repository root):
  python tools/walkthrough/record_walkthrough.py
  python tools/walkthrough/record_walkthrough.py --headed      # watch it run
Output: tools/walkthrough/output/walkthrough.mp4
"""
from __future__ import annotations

import argparse
import contextlib
import re
import shutil
import subprocess
import sys
import tempfile
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from playwright.sync_api import Page, TimeoutError as PlaywrightTimeout, sync_playwright

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"
OUT = Path(__file__).resolve().parent / "output"
WIDTH, HEIGHT = 1280, 720
LIVE_URL = "https://property-cleaner-manmeet.streamlit.app/"
SAMPLE_RATE = 22050
PAUSE_AFTER_NARRATION = 0.8          # seconds of quiet between steps


# ---------------------------------------------------------------------------
# Driving the app
# ---------------------------------------------------------------------------


class App:
    """Finds the Streamlit app (inside Streamlit Cloud's frame, or the page
    itself when run locally) and acts on it the way a person would."""

    def __init__(self, page: Page):
        self.page = page

    def frame(self, timeout: float = 120):
        deadline = time.time() + timeout
        while time.time() < deadline:
            for f in self.page.frames:
                with contextlib.suppress(Exception):
                    if f.locator('[data-testid="stSidebarNav"]').count():
                        return f
            time.sleep(0.5)
        raise RuntimeError("The app didn't appear. Is the URL right, and is the app running?")

    def settle(self, extra: float = 0.8) -> None:
        """Wait for Streamlit to finish rerunning (its 'Running…' indicator disappears)."""
        with contextlib.suppress(PlaywrightTimeout):
            self.frame().locator('[data-testid="stStatusWidget"]').wait_for(state="hidden", timeout=120_000)
        time.sleep(extra)

    def mark(self, locator) -> None:
        """Outline an element briefly: the recording doesn't show the mouse."""
        with contextlib.suppress(Exception):
            locator.evaluate("""el => { el.style.outline = '3px solid #E4572E'; el.style.outlineOffset = '3px';
                                         setTimeout(() => { el.style.outline = ''; }, 1600); }""")

    def show(self, locator, pause: float = 1.2) -> None:
        """Scroll an element smoothly to the top of the view."""
        locator.first.evaluate("el => el.scrollIntoView({behavior: 'smooth', block: 'start'})")
        time.sleep(pause)

    def show_text(self, text: str, pause: float = 1.2, timeout: float = 30) -> None:
        locator = self.frame().get_by_text(text, exact=False).first
        locator.wait_for(timeout=timeout * 1000)
        self.show(locator, pause)

    def click(self, locator, pause: float = 0.8) -> None:
        locator = locator.first
        locator.scroll_into_view_if_needed()
        self.mark(locator)
        time.sleep(pause)
        locator.click()
        self.settle()

    def button(self, name: str | re.Pattern):
        return self.frame().get_by_role("button", name=name)

    def type_into(self, locator, text: str) -> None:
        locator = locator.first
        locator.scroll_into_view_if_needed()
        self.mark(locator)
        locator.click()
        locator.fill("")
        locator.press_sequentially(text, delay=80)
        locator.press("Enter")
        self.settle()

    def go(self, page_title: str) -> None:
        self.click(self.frame().locator('[data-testid="stSidebarNav"] a').filter(has_text=page_title))
        self.frame().get_by_role("heading", name=page_title).first.wait_for(timeout=30_000)
        time.sleep(0.6)

    def upload(self, path: Path) -> None:
        f = self.frame()
        uploader = f.locator('[data-testid="stFileUploader"]')
        self.mark(uploader)
        uploader.locator('input[type="file"]').set_input_files(str(path))
        f.get_by_text(path.name).first.wait_for(timeout=30_000)
        self.settle()

    def wait_for_text(self, text: str, timeout: float = 120) -> None:
        self.frame().get_by_text(text, exact=False).first.wait_for(timeout=timeout * 1000)
        self.settle(0.5)

    def to_top(self) -> None:
        self.show(self.frame().get_by_role("heading").first, pause=1.0)


def open_app(page: Page, url: str) -> App:
    """Open the app, waking it if Streamlit Cloud has put it to sleep."""
    page.goto(url, wait_until="domcontentloaded", timeout=120_000)
    app = App(page)
    deadline = time.time() + 300
    while time.time() < deadline:
        wake = page.get_by_role("button", name=re.compile("get this app back up", re.I))
        with contextlib.suppress(Exception):
            if wake.count():
                print("  The app was asleep; waking it (this can take a minute)…")
                wake.first.click()
        with contextlib.suppress(RuntimeError):
            app.frame(timeout=3)
            app.settle(1.5)
            return app
    raise RuntimeError("The app didn't load within 5 minutes.")


# ---------------------------------------------------------------------------
# The steps: what the viewer hears, and what the browser does meanwhile
# ---------------------------------------------------------------------------


@dataclass
class Step:
    name: str
    narration: str
    action: Callable[[App, argparse.Namespace], None]


def intro(app: App, args) -> None:
    app.to_top()


def enter_name(app: App, args) -> None:
    box = app.frame().locator('[data-testid="stSidebar"]').get_by_role("textbox", name="Your name", exact=True)
    app.type_into(box, args.name)


def import_messy(app: App, args) -> None:
    app.upload(DATA / "messy-properties.csv")
    app.click(app.button("Import file"))
    app.wait_for_text("187 rows arrived", timeout=180)
    app.show_text("Data quality", pause=0.5)


def report(app: App, args) -> None:
    app.show_text("Data quality", pause=0.5)
    check_screen(app, f"{args.numbers['quality']}%")


def check_screen(app: App, text: str) -> None:
    """Warn if the app doesn't show what the narration says."""
    try:
        app.frame().get_by_text(text, exact=True).first.wait_for(timeout=10_000)
    except PlaywrightTimeout:
        print(f"  ! The narration says {text}, but the app doesn't show it. Check the video before using it.")


def found_table(app: App, args) -> None:
    app.show_text("What was found, and what happened to it", pause=7)
    app.show_text("Dates written with", pause=1)


def sources_table(app: App, args) -> None:
    app.show_text("Sources, worst first")


def open_queue(app: App, args) -> None:
    app.to_top()
    app.click(app.button(re.compile(r"^Open the review queue")))
    app.wait_for_text("4347 Ash Ave")
    time.sleep(4)
    app.show_text("Suggested because", pause=1)


def decide(app: App, args) -> None:
    app.click(app.button(re.compile(r"^Use \$322,000")))
    app.wait_for_text("is now $322,000")


def house_history(app: App, args) -> None:
    app.go("Properties")
    app.type_into(app.frame().get_by_role("textbox", name="Find by address", exact=True), "4347 Ash")
    app.wait_for_text("4347 Ash Ave, Indianapolis")
    time.sleep(3)
    app.show_text("History", pause=9)
    app.show_text("Records, as received", pause=1)


def import_unseen(app: App, args) -> None:
    app.go("Imports")
    app.upload(DATA / "test-unseen.csv")
    app.click(app.button("Import file"))
    app.wait_for_text("10 rows arrived", timeout=180)
    app.show_text("Data quality", pause=0.5)


def unseen_report(app: App, args) -> None:
    app.show_text("Data quality", pause=0.5)
    check_screen(app, f"{args.numbers['unseen_quality']}%")
    time.sleep(6)
    app.show_text("One point per import", pause=6)
    app.show_text("Sources, worst first", pause=1)


def rules(app: App, args) -> None:
    app.go("Rules")
    time.sleep(2)
    app.click(app.frame().get_by_role("tab", name="Checks between numbers"))
    # Edit the grid like a person: select "Price per sqft", move to "Highest allowed", type, Enter.
    grid = app.frame().locator('[data-testid="stDataFrame"]:visible').first
    grid.scroll_into_view_if_needed()
    box = grid.bounding_box()
    app.page.mouse.click(box["x"] + 40, box["y"] + 38 + 17)
    time.sleep(0.5)
    for _ in range(2):
        app.page.keyboard.press("ArrowRight")
        time.sleep(0.3)
    app.page.keyboard.type("1000", delay=200)
    app.page.keyboard.press("Enter")
    app.settle()
    try:
        app.wait_for_text("Price per sqft, highest allowed: $600 → $1,000", timeout=20)
    except PlaywrightTimeout:
        print("  ! The Rules table edit didn't register; continuing without the preview.")
        return
    app.show_text("Your changes", pause=1)
    app.click(app.button(re.compile(r"^Preview on the last import")))
    app.wait_for_text("Would no longer need a person")
    app.show_text("Your changes", pause=1)


def export(app: App, args) -> None:
    app.go("Export")
    time.sleep(2)
    with app.page.expect_download(timeout=60_000) as download:
        app.click(app.button(re.compile(r"^Download")))
    download.value.save_as(OUT / "export.csv")


STEPS = [
    Step("intro", (
        "This is Property Cleaner. A property company gets listings from five sources, and nobody trusts the "
        "numbers. This app takes messy files in and produces data people can trust, with a record of what was "
        "fixed, what was flagged, and what a person still needs to decide. I'll import the messy sample, settle a "
        "decision, follow one house's history, import a second file, adjust a rule, and export."), intro),
    Step("name", (
        "Every import and every decision is recorded with a person's name, so the first thing I do is enter "
        "mine."), enter_name),
    Step("import_messy", (
        "Now I upload messy-properties.csv, the 187-row file from the brief, exactly as it came. In one step the "
        "app standardizes it, checks it, and merges duplicates, and it saves all of that together or not at all, "
        "so a bad file can't leave good data half changed."),
        import_messy),
    Step("report", (
        "One screen answers the manager's questions. 187 rows from five sources became 120 houses: 67 rows were "
        "the same houses arriving from different sources. Records are matched on standardized address, city and "
        "state, because the sources' own IDs were reused for different houses. 94 houses are ready to use, and 26 need a decision. The quality score, {quality} "
        "percent, is the share of rows that were usable as sent. Formatting fixes, like capital letters, don't "
        "count against a source."), report),
    Step("found", (
        "This table follows every problem type: how many were found, how many were fixed automatically, how many "
        "were left empty with nothing to decide, and how many need a person. Take impossible values, like a "
        "twelve-dollar price. There were twenty: ten were replaced by a good value from another source, and five "
        "prices now need a person. The note below explains how ambiguous dates were read: day first, because "
        "twenty-five dates in this file can only be read that way."), found_table),
    Step("sources", (
        "Sources are listed worst first, so the company knows which feed to push back on. From the next import "
        "on, each source is compared with its previous one."), sources_table),
    Step("queue", (
        "The review queue shows one decision at a time, most important first. At 4347 Ash Avenue, two sources "
        "disagree on the price. Legacy System says 322 thousand, and County Records says 341 thousand. The app "
        "suggests 322 thousand, and shows why: when sources disagreed on a price before, Legacy System matched "
        "the final price two times out of two, and County Records none out of two. No source is trusted by "
        "default; trust is earned per field, from evidence."), open_queue),
    Step("decide", (
        "I accept the suggestion. The decision is saved with my name, the house becomes ready, and a later "
        "import can't quietly overwrite the price."), decide),
    Step("history", (
        "On the properties page, the house explains its own history: every automatic fix, the disagreement, and "
        "my decision, with who made each change, from what, to what, and why. Below are its records exactly as "
        "each source sent them."), house_history),
    Step("import_unseen", (
        "Next, a second file the rules were never tuned on: different column names, new states, New Jersey and "
        "Massachusetts ZIP codes that lost their leading zero, a 950-dollar price, dates where the day and month "
        "can't be told apart, a near-duplicate address, and a new price for a house that's already approved."),
        import_unseen),
    Step("unseen_report", (
        "Quality fell to {unseen_quality} percent, down {drop} points, and the chart now shows one point per import. Each source "
        "sent only one to three rows, so instead of claiming that a source got worse, the table says there are "
        "too few rows to compare. And the approved price for 2765 Walnut Drive stayed at 147 thousand: the new "
        "price waits in the review queue as a proposed change."), unseen_report),
    Step("rules", (
        "Rules can be read and changed without code. The limit of 600 dollars per square foot was learned from "
        "the sample's markets, so it flags an ordinary Boston condo. I raise it to 1,000 dollars. The page lists "
        "the change in plain words, and the preview re-runs the last import: the two Boston questions would go "
        "away. Nothing takes effect until someone saves it with a reason, and every version is kept."), rules),
    Step("export", (
        "Finally, the export: clean data as a CSV, ready properties only by default, with the sources behind "
        "each one. The decisions behind every rule are in the repository's decision log. Thanks for watching."),
        export),
]


# ---------------------------------------------------------------------------
# The numbers the narration quotes
# ---------------------------------------------------------------------------


def expected_numbers(today) -> dict:
    """Run the app's own cleaning code on both files, as of today.

    The quality score depends on the date (listing dates after today are
    flagged, and the sample has some in late December), so the narration's
    numbers are worked out on the day of recording rather than written in."""
    sys.path.insert(0, str(ROOT))
    from propclean.pipeline import run_import, summarize
    from propclean.rules import load_rules
    from propclean.schema import map_columns, read_csv, to_canonical_rows

    rules = load_rules()

    def summary(name: str) -> dict:
        headers, rows = read_csv(DATA / name)
        return summarize(run_import(to_canonical_rows(rows, map_columns(headers, rules)), rules, today=today), rules)

    messy, unseen = summary("messy-properties.csv"), summary("test-unseen.csv")
    return {"quality": f"{messy['arrival_quality']:g}", "unseen_quality": f"{unseen['arrival_quality']:g}",
            "drop": f"{abs(round(unseen['arrival_quality'] - messy['arrival_quality'], 1)):g}"}


# ---------------------------------------------------------------------------
# Narration
# ---------------------------------------------------------------------------


def run(cmd: list[str]) -> str:
    result = subprocess.run(cmd, capture_output=True, text=True)
    if result.returncode != 0:
        sys.exit(f"Command failed: {' '.join(cmd[:3])} …\n{result.stderr[-1500:]}")
    return result.stdout


def wav_seconds(path: Path) -> float:
    with wave.open(str(path)) as w:
        return w.getnframes() / w.getframerate()


def make_narration(work: Path, args, numbers: dict) -> list[tuple[Path, float]]:
    voice = []
    if not args.silent_voice and args.voice:
        voices = run(["say", "-v", "?"])
        if re.search(rf"^{re.escape(args.voice)}\s", voices, re.M):
            voice = ["-v", args.voice]
        else:
            print(f"  Voice '{args.voice}' isn't installed; using the default voice. (List voices: say -v '?')")
    clips = []
    for n, step in enumerate(STEPS, start=1):
        wav = work / f"{n:02d}-{step.name}.wav"
        text = step.narration.format(**numbers)
        if args.silent_voice:          # for testing without macOS: silence as long as the speech would be
            seconds = len(text.split()) / args.rate * 60
            run(["ffmpeg", "-y", "-loglevel", "error", "-f", "lavfi", "-i", f"anullsrc=r={SAMPLE_RATE}:cl=mono",
                 "-t", f"{seconds:.2f}", "-c:a", "pcm_s16le", str(wav)])
        else:
            aiff = work / f"{n:02d}-{step.name}.aiff"
            run(["say", *voice, "-r", str(args.rate), "-o", str(aiff), text])
            run(["ffmpeg", "-y", "-loglevel", "error", "-i", str(aiff), "-ar", str(SAMPLE_RATE), "-ac", "1",
                 "-c:a", "pcm_s16le", str(wav)])
        clips.append((wav, wav_seconds(wav)))
    return clips


def assemble_narration(clips: list[tuple[Path, float]], offsets: list[float], total: float, out: Path) -> None:
    """One narration track: each clip placed at the second its step started."""
    track = bytearray(int(total * SAMPLE_RATE) * 2)
    for (path, _), offset in zip(clips, offsets):
        with wave.open(str(path)) as w:
            data = w.readframes(w.getnframes())
        start = int(offset * SAMPLE_RATE) * 2
        end = min(start + len(data), len(track))
        track[start:end] = data[: end - start]
    with wave.open(str(out), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(SAMPLE_RATE)
        w.writeframes(bytes(track))


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url", default=LIVE_URL, help=f"the app to record (default: {LIVE_URL})")
    parser.add_argument("--name", default="Manmeet", help="the name typed into the app")
    parser.add_argument("--voice", default="Samantha", help="a macOS voice (list them: say -v '?')")
    parser.add_argument("--rate", type=int, default=180, help="speaking rate, words per minute")
    parser.add_argument("--headed", action="store_true", help="show the browser while recording")
    parser.add_argument("--silent-voice", action="store_true", help="silent narration (testing without macOS)")
    args = parser.parse_args()

    needed = ["ffmpeg", "ffprobe"] + ([] if args.silent_voice else ["say"])
    missing = [tool for tool in needed if shutil.which(tool) is None]
    if missing:
        sys.exit(f"Missing: {', '.join(missing)}. Install ffmpeg with: brew install ffmpeg")
    for f in ("messy-properties.csv", "test-unseen.csv"):
        if not (DATA / f).exists():
            sys.exit(f"Can't find {DATA / f}. Run this from the repository.")
    OUT.mkdir(exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix="walkthrough-"))

    from datetime import date
    args.numbers = expected_numbers(date.today())
    print(f"1/3 Narration (quality today: {args.numbers['quality']}%, then {args.numbers['unseen_quality']}%)")
    clips = make_narration(work, args, args.numbers)
    spoken = sum(seconds for _, seconds in clips)
    print(f"  {len(clips)} clips, {spoken / 60:.1f} minutes of speech")

    print(f"2/3 Recording {args.url} at {WIDTH}x{HEIGHT}")
    offsets: list[float] = []
    with sync_playwright() as p:
        browser = p.chromium.launch(headless=not args.headed)
        warm = browser.new_context(viewport={"width": WIDTH, "height": HEIGHT})
        app = open_app(warm.new_page(), args.url)           # wake the app before recording starts
        if not app.frame().get_by_text("No imports yet").count():
            browser.close()
            sys.exit("The app already has imports, so the narration's numbers wouldn't match.\n"
                     "Reset the database first: python -m propclean.db reset --yes")
        warm.close()

        context = browser.new_context(viewport={"width": WIDTH, "height": HEIGHT}, accept_downloads=True,
                                      record_video_dir=str(work), record_video_size={"width": WIDTH, "height": HEIGHT})
        page = context.new_page()
        t0 = time.monotonic()
        app = open_app(page, args.url)
        for step, (_, seconds) in zip(STEPS, clips):
            start = time.monotonic()
            offsets.append(start - t0)
            print(f"  {step.name} ({seconds:.0f}s)")
            try:
                step.action(app, args)
            except Exception as exc:
                shot = OUT / f"failed-{step.name}.png"
                with contextlib.suppress(Exception):
                    page.screenshot(path=str(shot))
                context.close()
                browser.close()
                sys.exit(f"Step '{step.name}' failed: {exc}\nScreenshot: {shot}")
            wait = seconds + PAUSE_AFTER_NARRATION - (time.monotonic() - start)
            if wait > 0:
                time.sleep(wait)
        time.sleep(1.5)
        end = time.monotonic() - t0
        video = Path(page.video.path())
        context.close()
        browser.close()

    print("3/3 Mixing")
    trim = max(0.0, offsets[0] - 0.5)                       # drop the blank page load at the start
    offsets = [o - trim for o in offsets]
    narration = work / "narration.wav"
    assemble_narration(clips, offsets, end - trim, narration)
    final = OUT / "walkthrough.mp4"
    run(["ffmpeg", "-y", "-loglevel", "error", "-ss", f"{trim:.2f}", "-i", str(video), "-i", str(narration),
         "-c:v", "libx264", "-preset", "medium", "-crf", "22", "-pix_fmt", "yuv420p", "-r", "30",
         "-c:a", "aac", "-b:a", "160k", "-af", "apad", "-shortest", "-movflags", "+faststart", str(final)])
    chapters = OUT / "chapters.txt"
    chapters.write_text("".join(f"{int(o // 60)}:{int(o % 60):02d} {s.name.replace('_', ' ')}\n"
                                for s, o in zip(STEPS, offsets)))
    seconds = float(run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of", "csv=p=0", str(final)]))
    print(f"Done: {final} ({int(seconds // 60)}:{int(seconds % 60):02d})")
    if seconds < 180:
        print("  ! Shorter than 3 minutes: run again with a slower voice, e.g. --rate 160.")
    elif seconds > 300:
        print("  ! Longer than 5 minutes: run again with a faster voice, e.g. --rate 200.")
    print(f"  Also saved: {OUT / 'export.csv'} (the export the video downloads), {chapters} (step times)")


if __name__ == "__main__":
    main()
