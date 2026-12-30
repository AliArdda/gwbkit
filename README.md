# gwbkit

**Say what you want on the screen. Get a working Ignition Perspective page.**

gwbkit is a free toolkit for Ignition and PLC work. Type "design a screen for the pasteurizer", or drop in a P&ID, a sketch or a photo of an old HMI. It finds the real tags, picks the symbols, routes the pipes, looks at its own work, and gives you a project to import.

![The studio, with a screen made from one sentence](docs/images/studio.png)

From a sketch:

| You drop in | You get |
| --- | --- |
| ![Hand drawn process sketch](docs/images/sketch.png) | ![Finished Perspective screen](docs/images/receiving.png) |

Both of these were made by Claude through gwbkit, for a juice plant that doesn't exist. Values in the preview are made up.

> **Status:** early, but tested on real gateways. Projects made by gwbkit have been loaded and clicked through on Ignition 8.1.57 and 8.3.11 trial gateways, against simulated PLCs. It hasn't run a real plant yet. [What was tested, and how to repeat it.](docs/TESTING.md)

## Try it

You need Python 3.9 or newer. Press the green Code button above, download the ZIP (or clone it), and in that folder run:

```
pip install .
gwbkit demo
```

Plain Python, nothing else to install, and it works offline. Only asking in plain words needs [Claude Code](https://code.claude.com), signed in once.

**AI not allowed where you work?** Run `gwbkit demo --no-ai`, or set `GWBKIT_NO_AI=1` on the computer, or use `gwbkit init --no-ai` to switch it off for one workspace for good. Claude is then never started, and everything else still works: press New screen, pick an area, and its equipment is laid out by ordinary rules for you to arrange and connect.

## Use it on your own project

```
gwbkit init my-hmi --from my-gateway.gwbk
gwbkit studio my-hmi
```

`--from` takes any of these:

| File | Devices | Tags and UDTs |
| --- | --- | --- |
| `.gwbk` from Ignition 8.0, 8.1 or 8.3 | yes | yes |
| 8.3 gateway data folder, or a git repo of one | yes | yes |
| JSON tag export from the Designer (8.1 or 8.3) | no | yes |
| `.L5X` from Studio 5000 | no | yes |
| Nothing | no | no, but you can still draw |

Tag exports and L5X files don't say where they belong. If that isn't the top of `[default]`, add `--base "[default]Plant 1"`.

Prefer a terminal? `gwbkit design my-hmi "add a trend of tank levels"`. Or run `claude` inside the folder and just talk: `init` sets up the tools for it.

## How it works

1. **Your tags are the source.** gwbkit reads the UDTs: members, units, ranges, alarm limits, descriptions and history.
2. **Claude writes a short description** of the screen: this tank, that pump, connected like so. It never writes Perspective code.
3. **gwbkit draws it.** Ordinary, tested Python picks positions, routes pipes around equipment, binds the tags and builds the views. A tag that doesn't exist is refused, with the closest real one suggested.
4. **Claude looks at a picture of the result** and fixes what's crowded or unclear.
5. **You export** a normal Perspective project you can open and edit in the Designer.

Because the AI only describes and never codes, the output is consistent, and you can write the same description yourself: `gwbkit guide` explains it, and Edit as text in the studio shows it.

## What an operator gets

![A process screen with an alarm, on a real gateway](docs/images/blending.png)

The conventions come from ISA-101 style high performance HMI practice and the public style guides of the big vendors, so people who run plants already know how to read it. There's no option to change them per screen, which is what keeps a whole project consistent.

- **The same header on every page:** the page name, the alarm to look at first, how many there are of each priority, lost devices, the user and the time.
- **A menu that shows where the trouble is.** Each button carries the highest alarm on its page.
- **Alarm priority has a shape, a number and a colour:** red square 1, orange triangle 2, yellow triangle 3, purple circle 4. The frame around the equipment blinks until someone acknowledges it.
- **Running is white, stopped is grey, and it says so in words.** Nothing depends on seeing colour.
- **Numbers with their limits.** Levels and bars show the normal range, and a reading that passes a limit gets an H or an L.
- **Faceplates** with Home, Alarms and Trend tabs, on the right so they don't cover the drawing.
- **Light or dark**, and it stays grey until something needs attention.

Big plants split into sites and areas, and an alarm shows at every level above it.

**A dead PLC never looks healthy.** Readings with bad quality are flagged, equipment without data says so on the overview, and the header shows how many devices are down on every page.

**Controls are off unless you ask.** Screens only display. If you ask for a start button or a setpoint, it asks the operator to confirm, and setpoints are checked against a range. Tags the PLC only reports, like a discrete input, are refused. Interlocks and permissions still belong in the PLC and in Ignition's security.

## What a designer gets

Ordinary Perspective you can take over by hand:

- **Flex containers** for every page, tile, faceplate, menu and header, so they adapt to the screen. Only process drawings use a coordinate container, because pipes have to meet equipment at exact points.
- **Each piece of equipment is one group** with its symbol, name, state, readings and alarm inside, so you can move or copy it as one thing.
- **Names you can find things by.** This is the Blending drawing in the Project Browser:

```
root                                flex
└ Drawing                           coordinate
  ├ Pipes                           one SVG: "Sugar Tank to Transfer Pump", "Sugar Tank to Transfer Pump arrow" ...
  ├ Sugar Tank                      coordinate
  │ ├ Symbol                        embedded view, Gwbkit/Symbols/Tank Level
  │ ├ Name
  │ ├ Level                         embedded view, Gwbkit/Parts/Reading
  │ ├ Temperature
  │ ├ Brix
  │ └ Alarm                         embedded view, Gwbkit/Parts/Alarm Frame
  ├ Transfer Pump
  │ └ ...
```

- **Shared parts.** A symbol, a reading or an alarm frame is one small view with parameters. Change it once and every screen follows.
- **One stylesheet.** The colours are named at the top of it, so a site standard is a few lines.

## Everything else it does

| Command | What it does |
| --- | --- |
| `gwbkit pages FILE -o hmi.zip` | Builds overview, area, faceplate, comparison, alarm and trend pages from your UDTs, with no AI |
| `gwbkit sim FILE` | Pretends to be every Modbus device in the backup, so you can test with no hardware |
| `gwbkit check FILE` | Finds configuration mistakes, listed below |
| `gwbkit diff OLD NEW` | Shows what changed between two backups |
| `gwbkit docs FILE -o FOLDER` | Writes searchable documentation and a Modbus register map |
| `gwbkit l5x FILE -o tags.json` | Turns a Studio 5000 export into Ignition UDTs and tags |
| `gwbkit export FOLDER -o hmi.zip` | Exports a workspace without opening the studio |
| `gwbkit shot FOLDER SCREEN -o out.png` | Saves a picture of a screen (needs Chrome or Edge) |
| `gwbkit mcp FOLDER` | Lets any MCP assistant look things up in your backups, read only |

`gwbkit COMMAND --help` lists the options.

`sim --write-devices` makes copies of your device files that point at the simulator. **Only put them on a test gateway.** `sim --strict` refuses addresses no tag uses, as many real devices do.

### In CI

If your gateway config is in git, one line keeps mistakes out of it. It exits with 1 when it finds an error:

```yaml
- run: pip install git+https://github.com/AliArdda/gwbkit && gwbkit check path/to/data
```

### What check finds

| Rule | Level | Finds |
| --- | --- | --- |
| DEV001 | error | Enabled Modbus devices with the same address and port. Exact copies of other device types are warnings |
| DEV002 | warning | Enabled devices with a blank or localhost address |
| DEV003 | info | Enabled devices no tag uses |
| OPC001 | error | OPC paths that use a missing device. A disabled device is a warning |
| OPC002 | warning | A 32 or 64 bit Modbus value that starts partway through another one |
| HIS001 | error | History turned on with no history provider, so nothing is recorded |
| UDT001 | error | Instances whose UDT definition is missing |
| UDT002 | error | Bindings that use a parameter the UDT doesn't have, including upper and lower case mismatches |
| UDT003 | error | `{Parameter}` saved as plain text in an OPC path |
| UDT004 | warning | Members with a device or unit ID typed in while the others use a parameter |
| UDT005 | warning | Instances that set a parameter the UDT doesn't have |
| UDT006 | warning | Instances of the same UDT that read exactly the same addresses |
| UDT007 | warning | Instances that override an OPC tag to memory or another source. A leftover typed in value is info |

Exit codes: 0 clean, 1 findings at or above `--fail-on` (default `error`), 2 the file couldn't be read.

## Privacy and safety

- gwbkit itself runs on your computer, has no dependencies, never connects to a gateway and never changes the file you give it.
- **When you ask Claude, the tag names, descriptions and pictures it looks at are sent to Anthropic** through your own Claude Code account. Check that you're allowed to share them first. The other commands send nothing.
- Claude gets only the design tools and permission to read files. It can't run commands, change other files or reach the internet from here.
- The studio only accepts connections from your own computer, through the link it prints.
- Always review a screen before operators use it. An AI can misread a drawing.
- Backups and exports hold addresses and site names. Don't attach them to issues. `init` sets up a `.gitignore` that keeps them out of git.

## Limits

- The preview is a close drawing of the views, not Perspective itself. Alarm tables and charts are samples.
- Alarms come from a small project script, `gwbkit`, that asks the alarm system once every two seconds for everyone. It counts every alarm on the gateway, not only this project's. If you copy views into another project, copy the script too.
- The style follows published guidance. It isn't certified to ISA-101, and your site's own standard comes first.
- `sim --write-devices` writes device files for 8.3 only. On 8.1, add the devices by hand.
- Comparison pages show the first 100 rows, and drawings show at most two units on one chart.
- Limits bound to another tag aren't drawn, because their value isn't in the file.
- It can read a picture of an Ignition Vision window or another HMI, but can't convert Vision windows directly.
- `l5x` skips alias tags, BOOL arrays, module defined types and anything with External Access set to None, and tells you how many.
- `check` doesn't look at scripts or existing views.

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Not affiliated with or endorsed by Inductive Automation, Rockwell Automation or Anthropic. Ignition and Studio 5000 are trademarks of their owners. MIT licensed.
