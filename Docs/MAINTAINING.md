# Maintaining SolidWorks-MCP

What a new maintainer needs that the code and the README do not say. The design
log is in [PROGRESS.md](PROGRESS.md).

## Taking over the repository

In this order:

1. Merge or close the open pull requests from the new owner's fork. GitHub
   refuses a transfer to an account that has a fork of the repository, so the
   fork has to go first (delete it once its branches are merged).
2. The old owner transfers the repository (Settings > General > Transfer
   ownership). The new owner accepts by e-mail **within one day**. Issues, pull
   requests and stars move along and old links redirect. Nobody should create a
   repository or fork at the old address: that ends the redirects for good.
3. PyPI: an owner of `solidworks-mcp` adds a trusted publisher (Manage >
   Publishing) with the new owner and repository name, workflow `publish.yml`,
   environment `pypi`, and removes the old one. No token is stored anywhere.
4. Change the owner's name in these places:
   - `server.json`: `name` (`io.github.<owner>/solidworks-mcp`) and the
     repository URL. The MCP registry only takes the name of the account the
     release workflow runs under.
   - `README.md`: the `mcp-name` comment, which must equal that `name`; the
     links, the pictures and the takeover notice at the top.
   - `pyproject.toml`: the project URLs.
   - `glama.json`: `maintainers`.
   - The copyright line in `LICENSE` stays; add your own below it.
5. Publish a release. The registry checks the `mcp-name` comment in the README
   **on PyPI**, so the new name works only with a new version.
6. The old owner marks the old registry entry, logged in as the old account:

   ```bash
   mcp-publisher login github
   mcp-publisher status --status deprecated --all-versions --message "Moved to io.github.<owner>/solidworks-mcp" io.github.hjbaard/solidworks-mcp
   ```

## Making a release

1. Run the tests (next section).
2. Set the version in `pyproject.toml`, `server.json` (twice) and
   `src/solidworks_mcp/__init__.py`; give the CHANGELOG's Unreleased section the
   version and date; update the test and tool counts in the README.
3. Commit as `chore: release X.Y.Z`, tag it `vX.Y.Z`, push both.
4. Publish a GitHub release on that tag. `publish.yml` then runs the unit tests,
   uploads to PyPI and publishes `server.json` to the MCP registry. A version on
   PyPI cannot be replaced: a mistake needs a new one.
5. Check what users get: `uvx --refresh solidworks-mcp@X.Y.Z --selftest`. PyPI's
   index can lag a few minutes behind.

## Testing

- `pytest -m "not solidworks"` takes seconds and needs no SolidWorks. It is the
  only part GitHub Actions can run.
- `pytest` also runs the integration tests, about half an hour, on a running
  SolidWorks. Run all of them when shared code changed: sketching, face and edge
  selection, `_extrude_sketch`, `_require_model`, the quiet UI. For a separate
  new tool, its own test files and the fast layer say as much.
- Only one test run at a time: there is one SolidWorks. A client or a script
  using it meanwhile makes tests fail at random (a selftest gave 11 of 15).
- Save your own work first, and close it. Tests open, activate and close
  documents.
- Watch the memory: SolidWorks grows during a long run and can stop near the
  system's limit. Restart it before a full run.
- See a new test fail before trusting it: write it first, or break the code for
  a moment. Compare with a hand calculation, not with what the tool returned.

## Known traps

- **Always go through `run_guarded`**, also in a loose script. It sets
  `CommandInProgress` and keeps the window still. Without it, SolidWorks 2026
  SP4.0 crashed at random in `slduiu.dll` while sketching.
- **A call that never returns is usually a dialog.** SolidWorks waits for a
  click and COM waits with it; look at the screen first. Known ones: "input
  dimension value" and, for an assembly STEP opened as a part with 3D
  Interconnect on, "New SOLIDWORKS Document". Both are handled now.
- **Enhanced graphics performance** makes drawings slower and slower, and then
  come out without dimensions. The README tells users to switch it off.
- **"OK" from the API means little.** SolidWorks takes unknown thread sizes, and
  refuses changes without an error. Measure the result, or read it back.
- **A person's settings change results**: default templates (units, Z-up), 3D
  Interconnect, picture capture. When a tool has to change one, put it back in a
  `finally`.
- **Names are translated.** Planes, features and views have other names in other
  languages; find them by type or by geometry. `GetTypeName2` is not translated.
- **An object is gone once its document is closed.** Read names and numbers
  before closing it ("The object invoked has disconnected from its clients").
- **Makers files** do not open in a commercial SolidWorks. Do not add templates
  or test parts made with it.
- **IGES parts** come in a few hundredths of a mm³ off. That is the format, not
  the import.
- **Several servers on one SolidWorks** can undo each other's settings; see
  `SOLIDWORKS_MCP_KEEP_DIM_INPUT_OFF` in the README.

## Open ends

- #33: a Z-up default template turns the parts. Idea: ship a blank Y-up
  `.prtdot`, made in a commercial SolidWorks, and use it only then.
- #36, #37 and #38 were reviewed; the remarks are in the pull requests.
- #38 has a live test that starts a second SolidWorks. Do not run it on a
  SolidWorks that only starts from the 3DEXPERIENCE launcher.
- #44: 0 dimensions and a lost connection on SolidWorks 2024, not reproduced on
  2027.
