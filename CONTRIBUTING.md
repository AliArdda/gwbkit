# Contributing

Bug reports from real projects are the most useful thing you can send, described with made up names.

```
pip install -e ".[dev]"
pytest
```

- **A new symbol** is one entry in `symbols.py`: its shapes, ports and the words that suggest it.
- **A new check** is one function in `checks.py`, one planted problem in `samples.py`, one line in `tests/test_check.py` and one row in the README.
- **A page change** goes in `pages.py`. Run `gwbkit demo` to see it.
- Keep it free of dependencies, and keep generated pages display only.
- Never commit a real backup, tag export or PLC program, not even with the names changed.

Good first changes: more symbols, more built in Logix types in `l5x.py`, more function codes in `sim.py`, a page layout for wide control room screens.
