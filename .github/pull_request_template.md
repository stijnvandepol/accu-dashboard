## What changes for a household

## How it was verified

- [ ] `python -m unittest discover -s tests` and `node tests/homey/test_uitvoerder.js`
- [ ] `ruff check app tests`
- [ ] `python tests/tools/compare_fixtures.py` still matches, or the difference is intended and explained
- [ ] `CHANGELOG.md` updated
- [ ] No secrets, addresses or device ids added
