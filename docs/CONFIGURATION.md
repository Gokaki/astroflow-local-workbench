# Configuration

Set `ASTROFLOW_<NAME>` environment variables before importing backend modules. [workbench_config.py](../app/workbench_config.py) resolves relative paths against the checkout and reads them without creating directories. Empty paths and control characters are rejected. Vendor include paths also reject quotes and backslashes because they appear in generated include directives.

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

For local recipe work:

```sh
export ASTROFLOW_WORKSPACE=.local
export ASTROFLOW_ARCHIVE=inputs
python3 -B scripts/inspect_recipe.py tests/fixtures/synthetic_hoo_recipe.json
```

Set `ASTROFLOW_DISCOVERY_ROOT` to the image subtree you want to inspect. An explicit `scan(roots)` argument takes precedence. Native and archive operations also require the complete ownership-registry configuration; missing directories and live or unknown owners stop admission. Relative registry paths resolve against the checkout.

Use `ASTROFLOW_DISCOVERY_ALIASES` to recognize existing filename or folder labels. Recognized acquisition headers take precedence over filename hints. For example:

```sh
export ASTROFLOW_DISCOVERY_ALIASES='{"ignored_parent_names":["calibration-dark-flat-bias"],"roles":{"bias":["zero-counts"]}}'
```

The filename is checked before nearby parent names. At each level, English role words take precedence over configured aliases; aliases apply when no English role hint is found. Aliases match complete filenames or individual nearby parent names, ignoring case. Supported roles are `darkflat`, `bias`, `dark`, `flat` and `light`; contradictory aliases, duplicate JSON keys and malformed settings are rejected. When reading an older archive, supply its actual local labels through this setting.

## Configure native tools

Check each adapter's supported tool version, profile, source/model hashes and prior execution receipts before running it. Generated vendor includes use the configured directories, and a changed vendor hash stops execution. The RC extension route uses `--new=1`, so `ASTROFLOW_PI_PROFILE` must resolve to the current macOS account's `~/Library/PixInsight/core-001-pxi.settings`. Choose the actual launch profile; the default path is unconfigured.

GraXpert's retained reduction path requires its separate NumPy 1.24.3 runtime. The numerical tests use a newer environment. The XISF reader requires `xisf` 1.0.1 and the source SHA recorded in `native_xisf.py`. Install the appropriate local dependencies and models separately. The optional C build in `.local/native` supports sampler tests; native mosaic reuse additionally requires its original build receipt and identity checks under `app/native`. That receipt is kept outside this package. Archive extraction uses macOS `libarchive`; process ownership, Finder actions and resource locks also have operating-system-specific behavior.

## Already-local catalog inputs

Provide existing local XP catalog directories through `source_directories` or `ASTROFLOW_SPECTRAL_CATALOG`. [spectral_catalog.py](../app/spectral_catalog.py) checks the target's HEALPix coverage, pinned uncompressed hashes, binary headers, monotonic indexes and record lengths before creating a fresh output directory. It then copies and verifies the required chunks. Missing, incompatible or unresolved-checksum chunks raise `CatalogError`; supply a complete compatible local catalog to proceed. The recipe policy is `verified_local`.

For [shared_panel_astrometry.py](../app/shared_panel_astrometry.py), provide `local_catalogs.panel1` and `local_catalogs.panel2`, each with an absolute local `path` and complete `sha256`. Use CSV or TSV compatible with ImageSolver 6.3.1 `CustomCatalog`: `id,alpha,delta` and optional `magnitude` or supported auxiliary fields. Legacy `Name,RA,Dec` headers are accepted. Coordinates use degrees. Rendering verifies both files, and the generated script checks them again before selecting `CatalogMode.prototype.LocalText` and the panel's `databasePath`. Supply the original-image identities, same-grid evidence and solver hints required by the packet. The renderer reads installed vendor sources to check identity and retain their attribution.

Bring your own local images, catalogs, models, profiles, licenses and execution records. These remain outside the source package. The historical service entry points are disabled. The static page uses `connect-src 'none'` and loads the offline navigation adapter.


### Local WCS and sequence registration

Pass an existing local FITS image with finite data and a finite nonsingular celestial WCS to `Job.spcc(source)`. It derives catalog coverage from the header, verifies the local XP chunks, runs the selected SPCC response model and saves the coefficient/statistics receipt. Missing WCS stops preparation with a request for an already-solved local image. Both the recipe and postprocess packet use `verified_local`.

For `astrometric_registration.align_channels`, prepare calibrated monochrome F32 FITS images with the requested TAN-SIP order and a matching `local_registration_sequence`. Set `registration.local_registration_sequence` in the recipe to forward that path to the job. The sequence needs reference-first channel order, `colors_` names and complete registration rows. Confirm that its transforms belong to these exact images. The function checks the sequence structure, copies the images into fresh files and remaps them using the supplied registration.

For `mosaic_projection.project_union`, provide calibrated local SIP WCS images and `job.options['local_mosaic_registration_sequence']` with the matching `panels_` names and image order. The function remaps science and support masks, then validates the union. `mosaic_anchor_projection.solve_new_l_basis` reads existing local L-anchor SIP WCS and input hashes. Its callable name and `fresh_owned_l_solve` mode key support older callers; the receipt identifies the local input basis. Verify the resulting stellar geometry before accepting a mosaic.
