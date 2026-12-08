# AstroFlow Local Workbench

AstroFlow grew from a practical astrophotography requirement: inspect mixed image material, configure a processing workflow, preserve the originals, and compare derived images before accepting a result. This repository preserves the actual Python implementation and the retired browser interface. It provides a small, reproducible entry into the software through recipe validation, numerical checks and an offline interface view.

The project owner defined the image-processing requirements, reviewed workflow choices and compared image results. AI tools assisted with implementation, debugging, documentation and repository preparation.


## Who can use this source edition

An astrophotographer with mixed calibration and science material needs to know what can be processed, which settings produced an image and how to return to the original. A developer extending that workflow needs to inspect those decisions without starting a heavy native application for every source change. This edition provides recipe inspection, synthetic checks and the retired interface layout for that purpose.

The current checkout is a source review and numerical entry point. The historical interface is available offline; live server and launcher entry points are disabled. Full native image processing requires the installations, input permissions, identity records and compatibility work in [configuration](docs/CONFIGURATION.md).

### Start with an input you can inspect

| Step | Reader action | Expected result |
| --- | --- | --- |
| Review the workflow layout | Open [the historical interface](historical_ui/index.html) and switch between Process and Results | An offline notice and the retained layout; processing controls stay disabled and no backend requests run |
| Inspect a recipe | Use the `inspect_recipe.py` command below with `tests/fixtures/synthetic_hoo_recipe.json` | A normalized recipe and its scientific-intent hash |
| Check preservation and interpretation rules | Run the standard-library tests below | Checks of recipe identity, role/header interpretation and unchanged synthetic input identity |
| Inspect numerical behavior | Supply the numerical dependencies; optionally build the C sampler, then run the corresponding tests | Synthetic registration/FITS/kernel checks, separate from a native application run |
| Prepare a native workflow | Supply authorized images, compatible local tools and the required retained identity records | A basis for requalification; configuring paths alone does not enable or validate a live workflow |

```mermaid
flowchart LR
  A[Authorized image archive] --> I[Header and material inspection]
  R[Recipe and explicit configuration] --> V[Validation and plan]
  I --> V
  V --> N[Native tool execution: requalification required]
  N --> O[New outputs, receipts and comparison]
  O --> D[Owner reviews and accepts a result]
  T[Synthetic fixture] --> Q[Recipe and numerical checks available here]
  UI[Historical interface] --> L[Offline layout review only]
```

The upper path describes the retained application's processing design. The synthetic checks and offline interface are the available entry points in this source edition; the diagram does not imply a connected camera, image archive or running native service.

### Why these boundaries matter during iteration

Recipes separate scientific choices from execution, so a reviewer can compare settings and hashes before running an expensive stage. Header-based material roles take precedence over filename hints, while configurable aliases accommodate an existing archive without renaming it. Input identity checks, fresh job directories and receipts keep a later result tied to its actual inputs. The sampler checks finite signed samples and valid support explicitly instead of clipping a questionable result into display range.

The offline interface and import checks let a contributor inspect layout or module behavior without opening native hosts or network listeners. This supports focused iteration without claiming a measured speedup or a new full-workflow verification.

The owner defined processing needs, selected workflow priorities and reviewed image comparisons. Implementation, debugging and test preparation used AI assistance. The source and attribution records identify the external applications and the retained project code; no proprietary application or model installation is supplied.

Read the [module flow and entry points](docs/architecture.md) to follow a recipe through material inspection, validation, execution adapters and result evidence.

## Requirements, decisions and implementation

| Requirement | Decision and actual implementation | Check included here |
|---|---|---|
| Preserve original material and know which input produced a result | Fresh job directories in [engine.py](app/engine.py); file digests, statistics and receipts in [provenance.py](app/provenance.py); owned-process handling in [native_ownership.py](app/native_ownership.py) | Read a synthetic FITS file and verify its digest remains unchanged |
| Configure processing without losing the scientific settings | Versioned recipes, normalization, descriptors and recipe hashes in [schema.py](app/schema.py); validation and planning remain separate from execution | Validate recipe identity and revision, check normalization stability and detect an interpolation change through its hash |
| Handle calibration evidence explicitly | [catalog.py](app/catalog.py) inspects headers; [calibration_units.py](app/calibration_units.py) distinguishes encoding assumptions from declared numerical units | Header fixtures cover relative samples, ambiguous physical units and malformed scale declarations |
| Register and combine images while tracking valid coverage | Retained astrometric, affine, mosaic, support-domain and radiometry modules; [analytic_sampler.py](app/analytic_sampler.py) wraps the project's C Lanczos4 sampler | Projective bounds, pole rejection, affine orientation, endian handling, signed samples and invalid-mask rejection |
| Use established astronomy applications | Siril, PixInsight and GraXpert adapters generate commands, check identities and retain receipts; [resources.py](app/resources.py) serializes heavy stages | Module-import audit blocks subprocess creation and socket operations |
| Review workflows visually | Historical material selection, processing, recipe editor and results interface preserved in [historical_ui/](historical_ui/) | A static entry loads from disk, with service requests prohibited and processing controls disabled |

## Try the reproducible parts

From the repository root, with Python available:

```sh
python3 -B -m unittest discover -s tests -p test_core.py -v
```

This runs the standard-library checks. For the numerical checks, use a Python environment with [requirements-numerics.txt](requirements-numerics.txt). The locally tested versions are in [docs/VALIDATION.md](docs/VALIDATION.md). Validation used an existing local environment.

```sh
# Optional: build the project's small C sampler with a local C compiler.
python3 -B scripts/build_sampler.py

# Synthetic numerical/FITS checks and compiled-sampler checks.
python3 -B -m unittest discover -s tests -v

# Audit every retained Python module; no native applications or listener.
python3 -B scripts/audit_imports.py

# Print a normalized synthetic recipe and its scientific-intent hash.
python3 -B scripts/inspect_recipe.py tests/fixtures/synthetic_hoo_recipe.json
```

Open [historical_ui/index.html](historical_ui/index.html) directly in a browser for the offline view. It loads local files with processing controls disabled. The historical application scripts remain alongside it as readable source. See [docs/HISTORICAL_UI.md](docs/HISTORICAL_UI.md) for what this view preserves.

## Scope and current status

The retained backend covers discovery, calibration review, integration, registration, linear processing, mosaics, photometry, preview/finishing branches, provenance and native-tool coordination. The historical UI/server and the current backend come from separate retained locations; server and launcher entry points are disabled.

Initial validation passed 14 tests, imported 110 Python modules while blocking subprocess/socket operations, and checked the offline page in a browser. The subsequent focused source review and configuration fixes are recorded in [docs/SOURCE_REVIEW.md](docs/SOURCE_REVIEW.md); [docs/VALIDATION.md](docs/VALIDATION.md) contains the original checks.

Catalog preparation accepts already-local verified chunks; shared-panel astrometry rendering requires explicit local reference catalogs. See [the local catalog contract](docs/CONFIGURATION.md#already-local-catalog-inputs). SPCC accepts an already-solved local FITS image with valid celestial WCS; missing WCS stops before catalog preparation or native commands.

Full native processing and live UI/backend integration were not rerun. They require compatible local applications, licensed extensions where used, models, catalogs and historical receipts. The XISF reader also requires its pinned external backend. Configuration and identity requirements are in [docs/CONFIGURATION.md](docs/CONFIGURATION.md).

Image galleries and image-processing case studies belong in the separate `astrophotography-processing-study` collection.

## Repository layout

- `app/`: retained implementation, historical server/launcher and configurable path helper.
- `app/native/lanczos4.c`: project analytic sampling kernel; built binaries are excluded from the source inventory.
- `historical_ui/`: historical HTML/CSS/JavaScript and the static review adapter.
- `tests/`: small synthetic inputs and regression/contract checks.
- `scripts/`: recipe inspection, import audit and optional local kernel build.
- `docs/`: configuration, historical interface notes, validation and remaining work.

Generated test files and compiler outputs are kept under ignored `.local/`. Original source hashes, private locations and detailed conversion records are held separately by the owner.

## Remaining work

Select a native workflow and test material, then verify the dependency identities and historical receipts before enabling execution. Complete the distribution-rights review and select a license before publication; [THIRD_PARTY.md](THIRD_PARTY.md) records the attribution and external dependencies.
