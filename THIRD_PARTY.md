# Attribution and distribution status

This is a local source-review candidate. A distribution license for the project's own code has not been selected. Publication and redistribution rights remain to be reviewed.

PixInsight is developed by Pleiades Astrophoto and its contributors. Existing PixInsight attribution is preserved in the automatic STF and mosaic-rendering code. The mosaic renderer reads an installed vendor engine, retains its upstream license when generating a script, and checks the expected source identities. Vendor application source files are not bundled. PixInsight and commercial extensions require their own appropriate installations and licenses.

Siril and GraXpert are external applications. AstroFlow's adapters coordinate local installations; they do not include those applications or model weights. BlurXTerminator, NoiseXTerminator and StarXTerminator references describe optional historical extension support. No extension license, account configuration or proprietary AI model is supplied.

Python dependencies used by the checks include NumPy, Astropy, SciPy, Pillow, astropy-healpix and Requests. The optional XISF reader is an external dependency with a narrowly pinned historical profile. No dependency source, Python environment or catalog dataset is copied into this candidate.

`app/native/lanczos4.c` is the retained project analytic sampler. Its header explicitly distinguishes its numerical behavior from Siril/OpenCV equivalence. This preparation does not establish upstream ownership beyond the retained source attribution; the rights review should include this file along with the rest of the project.
