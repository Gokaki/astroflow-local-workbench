"""Declared numerical-domain evidence for the verified calibration decoder.

No pixels, gain guesses or conversions. BUNIT alone does not specify full-scale
normalization. Missing/count labels remain an explicit native-input convention
assumption; incompatible units/scales cannot be granted a mismatch waiver.
"""
import math


def native_unit_evidence(header,extension):
    h=header;sample=h.get('_AF_SAMPLE_FORMAT');bitpix=h.get('BITPIX')
    unit=str(h.get('BUNIT') or '').strip().strip("'").casefold()
    evidence={'bitpix':bitpix,'sample_format':sample,'bscale':h.get('BSCALE',1),
              'bzero':h.get('BZERO',0),'bunit':h.get('BUNIT'),
              'scope':'Primary header/encoding only; not measured pixel units or complete calibration provenance'}
    floating=bitpix in (-32,-64) or sample in {'Float32','Float64'}
    unsigned16=(bitpix==16 and h.get('BZERO',0)==32768 or sample=='UInt16')
    relative={'1','dimensionless','normalized','normalised','relative','normalized_adu','normalised_adu'}
    counts={'adu','count','counts','dn'}
    reason=''
    if h.get('BUNIT') is not None and type(h['BUNIT']) is not str:
        reason='BUNIT must be a textual unit declaration, not a Boolean or number.'
    try:
        if any(type(v) is bool for v in [evidence['bscale'],evidence['bzero']]):raise ValueError()
        scale=float(evidence['bscale']);zero=float(evidence['bzero'])
        if not math.isfinite(scale) or not math.isfinite(zero):raise ValueError()
        if floating and (scale!=1 or zero!=0):
            reason=reason or 'Scaled floating-point calibration has no verified numerical-domain conversion in this route.'
        if unsigned16 and scale!=1:
            reason=reason or 'Scaled unsigned16 calibration has no verified numerical-domain conversion in this route.'
    except (ValueError,TypeError,OverflowError):reason=reason or 'Calibration scaling declarations are malformed or nonfinite.'
    if not reason and floating and unit and unit not in relative|counts:
        reason=('Floating-point BUNIT='+str(h.get('BUNIT'))+' declares physical units but does not establish the normalized numerical scale required by this calibration route. '
                'This unit has no verified conversion in this route. Use a source with documented native normalized values; do not merely relabel its header. No implicit ADU/electron/exposure conversion is applied.')
    if not reason and unsigned16 and unit and unit not in counts|relative:
        reason='Unsigned16 BUNIT='+str(h.get('BUNIT'))+' has no verified conversion into the calibration processing domain.'
    if not reason and not (floating or unsigned16):
        reason='This source encoding has no verified calibration numerical-domain conversion: '+str(extension)+' / '+str(bitpix or sample)+'.'
    if reason:evidence.update(status='ambiguous',reason=reason)
    else:
        assumption=not unit or floating and unit in counts
        evidence.update(status='native_encoding_assumption' if assumption else 'documented_native_domain',
            reason=('The missing/count BUNIT label does not establish floating full-scale normalization. Native decoder input-domain convention is assumed; physical unit identity and scale are not certified. No implicit conversion is added.' if assumption else
                    'Declared relative samples or unsigned16 count encoding use the native decoder convention; this is documentary evidence, not a measured physical-unit audit.'))
    return evidence
