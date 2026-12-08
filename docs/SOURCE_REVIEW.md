# Source review

This review covers path checks and their callers, the C sampler and ctypes bridge, build flags, historical token handling and native profile configuration. The targeted test commands and results appear below; the initial numerical and browser results are in [validation](VALIDATION.md).

## Path conversion and input checks

The bodies of `engine.validate`, `engine.metadata_match`, `catalog.image_header` and `pixinsight_adapter._safe_output` retain the original syntax-tree semantics. In particular, input paths are resolved before allowed-root checks, current headers still determine processing eligibility, and output paths are resolved before archive protection. `catalog.describe` now delegates filename-role hints to the externally configurable helper described below; recognized header roles still take precedence.

The review corrected these export issues:

- An absent retained-registry environment variable previously reduced native admission to the production runs directory. Native and archive admission now both require explicit retained registries and retain missing-directory and live/unknown-owner blocking. Relative registry paths resolve against the checkout. The server's duplicate installation-specific registry list was removed.
- Empty environment paths previously resolved to the checkout directory. They now raise an error. Generated vendor include roots reject control characters, quotes and backslashes; the expected vendor content hashes remain unchanged.
- The translated default image subtree was fixed in the source. `ASTROFLOW_DISCOVERY_ROOT` now selects an existing subtree without renaming files; explicit scan roots still take precedence.
- Separating the writable workspace from the checkout left historical source lookups pointing at workspace `app/` paths. The geometry dependency filter and inspection sampler-receipt lookup now use their actual source directory. The historical static route uses `historical_ui/` and includes the offline adapter. The server main entry point remains disabled.
- The configurable PixInsight settings file could differ from the profile used by the retained `--new=1` launch command. Profile inspection now rejects a different path before reading it. The required macOS instance001 location is documented in [CONFIGURATION.md](CONFIGURATION.md).

The disabled launcher expects the historical environment and server to be colocated. Use its source to inspect that startup sequence; configure and test a native workflow through the requirements in [configuration](CONFIGURATION.md).

## C sampler and compilation

`app/native/lanczos4.c` and `app/analytic_sampler.py` are byte-identical to the original files. The ctypes signature matches the C function's 13 arguments and integer return type, including buffer sizes, height/width, byte-order flag and failure-index pointer. The bridge validates contiguous float32 source arrays, same-shape uint8 masks, flat native float64 coordinates and caller-supplied chunk row count.

The C implementation checks the full 8-by-8 support kernel, rejects malformed visited masks and nonfinite supported donors, preserves finite signed samples and reports overflow. On error, the caller must discard the entire chunk. The implementation uses stack buffers and no heap allocation; it performs no clipping, WCS work or threading.

The build script uses C99, `-O3`, `-fno-fast-math`, `-ffp-contract=off` and warnings as errors. It selects the platform library switch, adds `-fPIC` and `-lm`, and uses the local compiler selected by `CC`. The numerical source and build flags were unchanged in this review; the original compilation result is recorded in [validation](VALIDATION.md). The kernel's source header describes its numerical behavior and the limits of comparison with Siril/OpenCV.

## Paths, identity and tokens

The historical server creates its CSRF token at runtime with `secrets.token_urlsafe(32)`. Its JavaScript reads the bootstrap token and sends it in a request header. The source review found no stored token, owner home/volume path or email address. The offline page loads its navigation adapter in place of the service JavaScript.

Profile inspection checks only whether the named email/license configuration fields are populated and returns booleans; the source includes field names, not credential values. Runtime paths and file hashes in future local receipts remain local configuration/output data. Original locations and export diffs are held in the separate private preparation records.

## Targeted verification

```sh
python3 -B -m unittest discover -s tests -p test_source_review.py -v
```

Result: 10 passed. Cases cover blank/control-character configuration, unsafe include delimiters, relative/invalid registry lists, missing registry configuration, unknown owners, archive admission, symlink input/output boundaries, discovery overrides, source-directory geometry filtering and mismatched profile rejection. Registry/process inspection and settings parsing are mocked in the relevant cases; no native application is launched. Path-admission cases use small synthetic files in `.local/source-review`.

Use [VALIDATION.md](VALIDATION.md) to select numerical and kernel checks, and [CONFIGURATION.md](CONFIGURATION.md) to prepare the native tools and input records.


## External discovery aliases

The final language review moved two legacy local-language filename hints from encoded source strings to external JSON configuration. The candidate keeps English defaults and accepts archive-specific labels through `ASTROFLOW_DISCOVERY_ALIASES`. Header-derived frame roles still win. Eight focused cases check precedence within and across evidence levels, broad parent exclusions, exact aliases, conflicting assignments, duplicate JSON keys and malformed settings; the existing numerical/FITS checks are recorded separately.
