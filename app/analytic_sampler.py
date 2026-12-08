"""Small readonly-buffer ctypes bridge; no FITS, WCS, I/O, compiler, or identity work.

Caller must retain/seal original SCI and independent binary mask, own heavy permit,
check cancellation between <=64-row chunks, and discard failed chunks completely.
Source must be contiguous IEEE F32 of either endian; no copy/native-byte coercion.
Coordinates must already be contiguous native F64 and contain <=64 output rows.
This backend is analytic-lanczos4-f64-v1, NOT Siril/OpenCV bitwise-equivalent.
"""
import ctypes as C
import sys
import numpy as np

POLICY = 'analytic-lanczos4-f64-v1'
_ERRORS = {1:'invalid C ABI arguments',2:'nonbinary visited support mask',
           3:'nonfinite science in a fully supported 8x8 kernel',
           4:'invalid normalized analytic kernel',5:'nonfinite or F32-overflow output'}

class SamplingError(RuntimeError):
    pass

class AnalyticSampler:
    def __init__(self, library_path):
        self.library_path=str(library_path)
        self._lib=C.CDLL(self.library_path)
        self._fn=self._lib.af_lanczos4_f32_v1
        self._fn.argtypes=[C.c_void_p,C.c_size_t,C.c_void_p,C.c_size_t,
                          C.c_size_t,C.c_size_t,C.c_int,C.c_void_p,C.c_void_p,
                          C.c_size_t,C.c_void_p,C.c_void_p,C.POINTER(C.c_size_t)]
        self._fn.restype=C.c_int

    def sample(self, source, domain, x, y, *, output_rows):
        if type(output_rows) is not int or not 1 <= output_rows <= 64:
            raise ValueError('caller output_rows must be integer 1..64')
        if (not isinstance(source,np.ndarray) or source.ndim!=2 or
            source.dtype.kind!='f' or source.dtype.itemsize!=4 or
            not source.flags.c_contiguous or not all(source.shape)):
            raise ValueError('source must be nonempty contiguous 2D F32, either endian')
        if (not isinstance(domain,np.ndarray) or domain.dtype!=np.dtype('uint8') or
            domain.shape!=source.shape or not domain.flags.c_contiguous):
            raise ValueError('independent domain must be same-shape contiguous uint8')
        for coord in (x,y):
            if (not isinstance(coord,np.ndarray) or coord.dtype!=np.dtype('float64') or
                coord.ndim!=1 or not coord.flags.c_contiguous):
                raise ValueError('coordinates must be flat contiguous native F64')
        if x.shape!=y.shape or x.size % output_rows:
            raise ValueError('same-length coordinate arrays must form output_rows rows')
        # No implicit array conversion: supports readonly arrays/mmap and keeps owners alive.
        byteorder=source.dtype.byteorder
        big_endian=int(byteorder=='>' or (byteorder=='=' and sys.byteorder=='big'))
        output=np.zeros(x.size,dtype=np.float32)
        valid=np.zeros(x.size,dtype=np.uint8)
        bad=C.c_size_t()
        code=self._fn(source.ctypes.data,source.nbytes,domain.ctypes.data,domain.nbytes,
                      *source.shape,big_endian,x.ctypes.data,y.ctypes.data,x.size,
                      output.ctypes.data,valid.ctypes.data,C.byref(bad))
        if code:
            raise SamplingError(f'{_ERRORS.get(code,"unknown C error")}; coordinate_index={bad.value}')
        return output,valid
