# AstroFlow Local Workbench

Review an astrophotography workflow before running it: inspect a recipe, change processing settings and see the planned stages. AstroFlow also contains the Python implementation for image discovery, calibration review, integration, registration, mosaics and result inspection.

The recipe tools and synthetic checks run locally. The [historical interface](historical_ui/index.html) shows the Process and Results layouts with processing controls disabled. Native processing needs the local applications and setup described in [configuration](docs/CONFIGURATION.md).

## Start with a recipe

From the repository root, using Python 3:

```sh
python3 -B scripts/inspect_recipe.py tests/fixtures/synthetic_hoo_recipe.json --summary
```

The summary shows the H/O channels, selected image count, CPU and memory settings, and input warnings. The supplied recipe has empty image selections and unknown signal linearity. Use it to explore settings; select actual images and check their processing history before preparing a job.

List the resource controls and their allowed values:

```sh
python3 -B scripts/inspect_recipe.py tests/fixtures/synthetic_hoo_recipe.json --summary --fields resources
```

Change the thread ceiling and interpolation, review the changes and plan, then save a new recipe:

```sh
python3 -B scripts/inspect_recipe.py tests/fixtures/synthetic_hoo_recipe.json \
  --set resources.threads=2 --set 'registration.interpolation="linear"' \
  --summary --plan --output .local/recipes/linear-two-threads.json
```

`--set` accepts the paths listed by `--fields` and JSON values: numbers, `true`, `false`, `null`, or quoted strings. Edits pass through the existing recipe validator. A changed recipe keeps its identity and increments its revision once. The output must be a new path; the input stays unchanged. Omit `--output` to review edits before saving.

`resources.threads` limits native CPU threads; `null` leaves the choice automatic. `resources.siril_memory_ratio` sets Siril's memory ceiling as a fraction of free memory. The summary reports logical CPUs and flags a higher thread setting. Actual memory use depends on image size, processing stage and the native tool. See [configuration](docs/CONFIGURATION.md) before running a native workflow.

## Follow the processing code

Recipes store the settings separately from execution. Header-derived frame roles take precedence over filename hints, and configurable aliases let an existing archive keep its names. Fresh output directories, file hashes and receipts connect a result to its inputs.

```mermaid
flowchart LR
  I[Local image paths] --> H[Headers and material roles]
  R[Recipe settings] --> V[Validation and plan]
  H --> V
  V --> N[Configured native tools]
  N --> O[New outputs and receipts]
  O --> C[Compare and review results]
  T[Synthetic fixtures] --> Q[Recipe and numerical checks]
```

Read the [module guide](docs/architecture.md) for entry functions and intermediate outputs.

| Task | Implementation | Included check |
| --- | --- | --- |
| Identify material and interpret calibration units | [catalog.py](app/catalog.py), [calibration_units.py](app/calibration_units.py) | Header roles, ambiguous units and malformed scale declarations |
| Edit and validate processing settings | [schema.py](app/schema.py), [recipe CLI](scripts/inspect_recipe.py) | Recipe identity, revisions, parameter bounds and saved copies |
| Track input identity and processing results | [engine.py](app/engine.py), [provenance.py](app/provenance.py), [native_ownership.py](app/native_ownership.py) | Unchanged synthetic FITS hashes, statistics and process ownership rules |
| Register and combine images with valid support | Geometry, mosaic and radiometry modules; [analytic_sampler.py](app/analytic_sampler.py) wraps the project C Lanczos4 kernel | Orientation, projective poles, byte order, signed samples and invalid masks |
| Coordinate astronomy applications | Siril, PixInsight and GraXpert adapters; [resources.py](app/resources.py) serializes heavy stages | Module imports with subprocess and socket operations blocked |

## Run the checks

The core and recipe CLI tests use the Python standard library:

```sh
python3 -B -m unittest discover -s tests -p test_core.py -v
python3 -B -m unittest discover -s tests -p test_recipe_cli.py -v
```

For numerical checks, use an environment with [requirements-numerics.txt](requirements-numerics.txt). Tested dependency versions and recorded results are in [validation](docs/VALIDATION.md).

```sh
# Optional C sampler build with your local compiler.
python3 -B scripts/build_sampler.py

# Synthetic numerical, FITS and sampler checks.
python3 -B -m unittest discover -s tests -v

# Check imports while blocking subprocesses and sockets.
python3 -B scripts/audit_imports.py
```

Generated test files and compiler outputs go under ignored `.local/`. The initial checks passed 14 tests and imported 110 modules. Later local-catalog, WCS and recipe checks are recorded separately in [validation](docs/VALIDATION.md) and [source review](docs/SOURCE_REVIEW.md).

## Local inputs and native processing

SPCC requires an already-solved local FITS image with valid celestial WCS and verified local XP catalog chunks. Shared-panel astrometry requires explicit local reference catalogs. Sequence remapping requires calibrated SIP WCS images and matching local registration records. The [local input contract](docs/CONFIGURATION.md#already-local-catalog-inputs) describes each format and missing-input error.

Native workflows require compatible Siril, PixInsight or GraXpert installations, any licensed extensions used, local models/catalogs and the recorded dependency identities. Full native processing and live interface/backend integration remain to be tested for this edition. The historical server and launcher entry points are disabled; [interface notes](docs/HISTORICAL_UI.md) explain the offline view. The XISF reader requires its pinned external backend.

## Project work and files

I defined the image-processing requirements, designed the workflow and its user interactions, chose priorities and reviewed image comparisons. I used AI to help write and check code, investigate errors, run tests and prepare documentation so I could iterate on those decisions more efficiently. Image examples and processing decisions are in the separate `astrophotography-processing-study` collection.

- `app/`: processing implementation, historical service code and path configuration.
- `app/native/lanczos4.c`: analytic sampling kernel.
- `historical_ui/`: historical HTML/CSS/JavaScript and offline navigation.
- `tests/`: synthetic inputs and behavior checks.
- `scripts/`: recipe editing, import checks and the optional kernel build.
- `docs/`: configuration, module guide and validation records.

Original source hashes and preparation records are kept separately. The project license remains to be selected. [Third-party notices](THIRD_PARTY.md) identify external software and its requirements.
