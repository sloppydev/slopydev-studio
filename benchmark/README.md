# The standard test of SLOPYDEV

Does a change make SLOPYDEV better at making games? Each run starts from an empty project, gives the Producer the same wish and
the same hours, and then has the Critic hold the same exam. The builder is not told about the exam, and must stay
in its own project. If it opens this folder all the same, the result says `has_seen_exam`: do not count that run.

```powershell
python benchmark/run.py brawler      # or platformer, horror
python benchmark/run.py report       # all results so far
```

- Close Unreal first. A run takes up to 6 hours and about half an hour for the exam, and it uses your builder's and Google's limits.
- The installed plugin must be the same as this repository, or the run is refused: otherwise it would test old code.
- Projects are made in `Documents\SlopyBenchmark`, or in the folder you give with `--into`. They are never deleted.
- `results.jsonl` holds one line for each run.
- When a plan's usage limit is reached, the run waits for its end and gets the time back (`waited_h`), so it can take longer.
- A run that broke off, for example because of a fault or a closed Unreal, can go on with the hours it had left:
  `python benchmark/run.py brawler --resume <project folder>`. Its line in the results counts the `breaks`.
- The run's Unreal listens on its own port (8015), so opening another project does not disturb it. For a fair frame rate, better do not.
- Do not use the graphics card for other work during a run: the exam measures the frame rate too.

**Exam score:** each of the 10 checks counts 10 points when it works, 5 when it works but in a lazy way, else 0.
Since 25 December 2026 the Critic gets only these 10 questions. Before that it also had to check every promise of the plan in the same
time (`exam_rules` is missing in those lines, and the table marks them with `*`): such a score can be too low, so do not compare them.
A single run can be lucky. Do not trust a difference of less than about 10 points without a second run.
Do not change a wish or an exam in `games.json`: add a new game instead, or the old results cannot be compared.
