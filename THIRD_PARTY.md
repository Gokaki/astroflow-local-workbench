# Attribution and licenses

The project's own distribution license remains to be selected.

PixInsight is developed by Pleiades Astrophoto and its contributors. The automatic STF and mosaic-rendering code retain its attribution. The mosaic renderer reads an installed vendor engine, checks its source identity and includes the upstream license in generated scripts. Install PixInsight and any commercial extensions under their respective licenses. Vendor application source is kept outside this package.

Siril and GraXpert are separate local applications. Their executables and model weights are not included. BlurXTerminator, NoiseXTerminator and StarXTerminator references describe optional support in the historical adapters; using those routes requires the appropriate local extension, model and license.

The Python checks use NumPy, Astropy, SciPy, Pillow, astropy-healpix and Requests. The optional XISF reader requires the pinned version and source identity described in [configuration](docs/CONFIGURATION.md). Install dependencies in your own Python environment and provide compatible local catalogs.

`app/native/lanczos4.c` is the retained project analytic sampler. It has its own numerical behavior, described in the source header; bitwise equivalence to Siril or OpenCV is not established. Include this source in the project's ownership and license review.
