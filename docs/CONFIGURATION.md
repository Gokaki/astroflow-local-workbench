# Configuration and historical native dependencies

`app/workbench_config.py` resolves `ASTROFLOW_<NAME>` environment variables. Relative paths are resolved against this checkout. Importing the helper creates no directories. Set variables before importing backend modules because they retain their configured constants. Empty path values and control characters are rejected. Vendor include roots also reject quotes and backslashes because they are inserted into generated include directives.

| Variable | Default relative to checkout | Purpose |
|---|---|---|
| `ASTROFLOW_WORKSPACE` | `.local` | Job outputs, diagnostics and historical receipt lookup |
| `ASTROFLOW_ARCHIVE` | `inputs` | Read-only input archive root |
| `ASTROFLOW_DISCOVERY_ROOT` | `<archive>/astrophotography` | Default discovery subtree; explicit `scan(roots)` takes precedence |
| `ASTROFLOW_SIRIL` | `unconfigured/siril-cli` | Siril CLI executable |
| `ASTROFLOW_SIRIL_CONFIG` | `unconfigured/siril.ini` | Explicit local Siril configuration |
| `ASTROFLOW_PIXINSIGHT` | `unconfigured/PixInsight` | PixInsight executable |
| `ASTROFLOW_PI_APPLICATION` | `unconfigured/PixInsight.app` | Historical macOS application reveal/open action |
| `ASTROFLOW_PI_PROFILE` | `unconfigured/pixinsight.settings` | Existing macOS instance001 profile; validated against the native launch slot before reading |
| `ASTROFLOW_PI_LIBRARY` | `unconfigured/pi-library` | Local PixInsight extension models |
| `ASTROFLOW_PI_ADP` | `unconfigured/pi-adp` | Local vendor astronomy-script source directory |
| `ASTROFLOW_PI_INCLUDE` | `unconfigured/pi-include` | Vendor script includes |
| `ASTROFLOW_GRAXPERT` | `unconfigured/GraXpert` | GraXpert executable |
| `ASTROFLOW_GRAXPERT_SUPPORT` | `unconfigured/application-support` | Parent of `GraXpert` or `graxpert` preferences/model folders |
| `ASTROFLOW_GX_MEAN_PYTHON` | `unconfigured/gx-mean-python` | Historical exact NumPy 1.24.3 reduction runtime |
| `ASTROFLOW_GX_MEAN_PACKAGES` | `unconfigured/gx-site-packages` | That runtime's package directory |
| `ASTROFLOW_SPECTRAL_CATALOG` | `unconfigured/spectral-catalog` | Local catalog installation |
| `ASTROFLOW_RETAINED_REGISTRIES` | Unconfigured | OS-path-separator-delimited ownership registries; required for native/archive admission |
| `CC` | `cc` | Optional C compiler command for the project sampler |

Example for recipe work in a separate directory:

```sh
export ASTROFLOW_WORKSPACE=.local
export ASTROFLOW_ARCHIVE=inputs
python3 -B scripts/inspect_recipe.py tests/fixtures/synthetic_hoo_recipe.json
```

The source uses English folder defaults. Set `ASTROFLOW_DISCOVERY_ROOT` to the existing image subtree when its directory name differs; its default follows the configured archive. Explicit `scan(roots)` arguments retain precedence. Relative ownership-registry paths also resolve against the checkout. Native and archive admission require the complete retained-registry configuration and reject missing directories or live/unknown owners. Filename-role aliases are supplied through `ASTROFLOW_DISCOVERY_ALIASES` as JSON. This keeps local-language directory names in external configuration. English filename hints retain their original priority, and recognized acquisition headers take precedence. For example:

```sh
export ASTROFLOW_DISCOVERY_ALIASES='{"ignored_parent_names":["calibration-dark-flat-bias"],"roles":{"bias":["zero-counts"]}}'
```

The filename is checked before nearby parent names. At each level, English role words take precedence over configured aliases; aliases apply when no English role hint is found. Aliases match complete filenames or individual nearby parent names, ignoring case. Supported roles are `darkflat`, `bias`, `dark`, `flat` and `light`; contradictory aliases, duplicate JSON keys and malformed settings are rejected. When reading an older archive, supply its actual local labels through this setting.

## What a native requalification needs

The historical adapters encode specific assumptions about Siril, PixInsight, GraXpert, native profiles, exact source/model hashes and prior capability receipts. Setting an executable path alone does not establish compatibility. Generated vendor includes now follow configured directories, while expected vendor hashes are retained. A changed vendor source is still rejected. The RC extension route retains `--new=1`: `ASTROFLOW_PI_PROFILE` must resolve to the current macOS account's `~/Library/PixInsight/core-001-pxi.settings`. Arbitrary copied settings files cannot satisfy the native launch identity. The review edition's default placeholder is unconfigured.

GraXpert's historical numerical contract requires its separate NumPy 1.24.3 backend, distinct from the modern numerical-check environment. The native XISF reader expects `xisf` 1.0.1 and a pinned source SHA recorded in `native_xisf.py`; no external reader package or model is bundled here. The optional C build in `.local/native` supports sampler tests. Historical mosaic reuse still requires its original build receipt and identity checks under `app/native`; that receipt is excluded, so a test build does not qualify retained native mosaics. Archive extraction contains macOS `libarchive` assumptions. Native ownership inspection, Finder actions and resource locks also retain operating-system-specific behavior.

## Already-local catalog inputs

`app/spectral_catalog.py` accepts existing local directories through `source_directories` or `ASTROFLOW_SPECTRAL_CATALOG`. It checks the target's HEALPix coverage, the pinned uncompressed chunk hashes, binary header, monotonic index and record length. It checks all required chunks before creating a fresh output directory, then copies and verifies them. Missing, incompatible or unresolved-checksum chunks raise `CatalogError`; there is no acquisition fallback. Compatibility arguments from historical callers do not enable network operations. The synthetic recipe selects `verified_local`.

`app/shared_panel_astrometry.py` requires `local_catalogs` with `panel1` and `panel2` entries, each containing an absolute local `path` and complete `sha256`. Rendering verifies both files before producing a script. Supply a CSV or TSV compatible with the installed ImageSolver 6.3.1 `CustomCatalog` reader: `id,alpha,delta` plus optional `magnitude` and supported auxiliary fields; legacy `Name,RA,Dec` headers are also accepted. Sky coordinates follow that reader's degree convention. These are reader-supplied local reference stars. No catalog or acquisition utility is bundled. The generated script explicitly selects `CatalogMode.prototype.LocalText` and the panel's `databasePath`, and checks existence again before solving. Original-image, same-grid evidence, solver-hint, model-transfer and interpolation checks remain in place. Installed vendor sources are read for dependency identity and required attribution; no vendor source is copied or modified.

These module changes were checked without launching native applications. The `Job.spcc` wrapper accepts only an existing local FITS image with nonsingular finite celestial WCS, then uses verified local XP chunks for the original SPCC fit and coefficient checks. Service entry points intentionally raise an error in this edition. The static page has `connect-src 'none'` and does not load the historical application scripts.

Private acquisition records, actual image material, prior execution receipts, profiles, licenses, catalogs, model weights, Python environments and precompiled binaries were excluded. Native admission may therefore stop on unavailable evidence. No current installed-tool capability is claimed by this repository.


### Local WCS and sequence registration

`Job.spcc(source)` requires an existing local FITS image with finite nonsingular celestial WCS and finite image data. It derives target coverage from that header, verifies the local XP catalog and retains the original SPCC response selection, local-catalog fit, coefficient/statistics checks and receipt. Missing WCS produces an actionable local-input error before catalog preparation or a native call. The public schema and postprocess packet accept only `verified_local` catalog policy.

`astrometric_registration.align_channels` requires already-calibrated monochrome F32 FITS images with the requested TAN-SIP order plus a caller-supplied `local_registration_sequence`. This is also exposed as `registration.local_registration_sequence` in the recipe and forwarded through the job options. The local sequence must refer to the supplied channels in reference-first order with the expected `colors_` naming and complete registration rows. Images are copied into fresh working files, then only the existing local remap command is constructed. No astrometric solve is performed. The caller must establish that the supplied registration transforms belong to these input images; sequence structure checks alone do not prove that association.

`mosaic_projection.project_union` similarly requires `job.options['local_mosaic_registration_sequence']`, using the expected `panels_` sequence and image order, and already-calibrated local SIP WCS. Its downstream science/domain-mask remapping and union validation remain. `mosaic_anchor_projection.solve_new_l_basis` retains its legacy callable name but now reads existing local L-anchor SIP WCS and input hashes, without a native call. Its legacy `fresh_owned_l_solve` mode key is retained for downstream compatibility; the receipt states the already-local input basis. Missing local material stops these routes. Native remapping and scientific geometry acceptance require separate qualification.
