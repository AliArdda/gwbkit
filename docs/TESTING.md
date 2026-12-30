# Testing gwbkit

Three levels, easiest first. The first two need no Ignition. What has already been tested is at the end.

## 1. Does it run? (2 minutes)

```
pip install .
gwbkit demo
```

Your browser opens on a juice plant that doesn't exist. Check that you can:

- pick Blending, Pasteurizing and Receiving at the top, and Whole project
- drag a tank and see its pipes follow
- add equipment from the right and connect it with Pipe to
- press New screen, start with an area, and arrange what it gives you
- press Undo

## 2. Can it design? (5 minutes)

This needs [Claude Code](https://code.claude.com), signed in once with `claude`. In the studio, type:

1. `Design a process screen for the bottling line`
2. `Show the filler rate as a trend`
3. Drop in `docs/images/sketch.png` and type `Rebuild this using our real tags`

Then try to break it. Ask for equipment that isn't there: it should say so, not make up a tag.
Ask for a start button in the demo: it should refuse, because the demo's Running tags are read only, and ask which tag the PLC takes commands from. Give it a messy photo of a whiteboard.

To check the other tools with nothing but Python:

```
python examples/make_sample.py
gwbkit check examples/sample-with-problems.gwbk     (finds 13 planted problems)
gwbkit check examples/sample-clean.gwbk             (finds none)
```

## 3. Does it work in Ignition? (20 minutes)

Use a test gateway, never a live one. Ignition 8.1 and 8.3 run in trial mode for free, in two hour sessions. If you have Docker, the `inductiveautomation/ignition:8.3` image gives you one without installing anything.

1. **Tags.** In the Designer's Tag Browser, choose the `default` provider, then Import Tags, and pick `gwbkit-demo/test-tags.json`. These are memory tags, so you need no devices. Don't restore the demo's `.gwbk`: it only holds what gwbkit reads and isn't a full backup.
2. **Screens.** In the studio press Export for Ignition. On the gateway, find Projects, then Import Project, and pick the zip.
3. **Open** the project as a Perspective session and look at each page.
4. **Make something happen.** In the Tag Browser set `Juice Plant/Receiving/Raw Tank 1/Level` to 95. An orange frame blinks around the tank with a triangle and a 2, the reading gets an H, and the header names the alarm. Acknowledge it on the Alarms page and the blinking stops. Set a pump's `Running` to false: it turns grey and says Stopped.

Write down anything that differs from the studio's preview, with a screenshot:

| Look at | Should be |
| --- | --- |
| Symbols and pipes | Same shapes and places as the preview |
| Colours | Follow the light or dark theme |
| Clicking equipment | Opens its faceplate, with Home, Alarms and Trend tabs |
| Alarm frames | Appear within a second or two of the tag changing |
| Menu on the left | Opens every page |
| Overview with a device unplugged | Says No data on the equipment, and the header counts the device as down |
| Trends | Empty unless you turn on history for the tags |
| Devices | Bad quality, because the test gateway doesn't have those devices |

If something is wrong, open the view in the Designer. A red outline on a component names the property it didn't like, and that's the most useful thing to put in a bug report.

## The automated tests

```
pip install -e ".[dev]"
pytest
```

## What has been tested

Last run on 29 December 2026, version 0.3.0. Everything used made up plants or public sample files.

| What | How | Result |
| --- | --- | --- |
| Generated project | Loaded and clicked through on Ignition 8.3.11 and 8.1.57 | Every page opens, no errors in the browser or the gateway log |
| Alarms | Set off one of each priority, then acknowledged them | Right shape, number and colour in the header, menu, overview, tiles, drawing, faceplate and alarm list, on both versions. The blinking stops when acknowledged |
| Lost PLC | Stopped the simulated PLCs | Flagged on every page, and clears by itself |
| Controls | Confirmed a write, tried 99 on a 0 to 60 setpoint, tried a read only tag | Written, refused, refused |
| Big plant | 6,000 pieces of equipment, with names like `0`, `True`, `O'Brien's Tank` and Japanese | Pages open in 1 to 3 seconds |
| Simulator | Compared with what Ignition's own Modbus driver read | 229 of 229 values, across every data type, word order and addressing mode |
| 8.1 backups | Same plant saved by a real 8.1 and by 8.3 | Every tag and UDT setting identical |
| L5X | 587 public exports. The 60 largest were imported into Ignition | No crashes, 11,214 tags and 588 UDTs accepted, none refused |
| Damaged files | 44,000 operations on randomly corrupted input | No crashes |
| Layout | 4,000 random drawings | No overlaps, no pipe through equipment |
| Pictures | 11, including a tilted whiteboard photo, a blurry scan, a PDF, a sales chart and a picture with hidden instructions | 53 of 53 pieces of equipment and 45 of 45 connections right, the sales chart declined, the instructions ignored |

Not tested yet: a real plant, a real PLC, redundancy, Ignition Edge, Vision, and touch screens. If you try one, please say how it went.
