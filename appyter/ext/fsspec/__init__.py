import fsspec

# implementations are registered by name so they're only imported when used
#  (e.g. s3fs pulls in botocore, aiobotocore & httpx)
fsspec.register_implementation('writecache', 'appyter.ext.fsspec.writecache.WriteCacheFileSystem', clobber=True)
fsspec.register_implementation('chroot', 'appyter.ext.fsspec.chroot.ChrootFileSystem', clobber=True)
fsspec.register_implementation('sbfs', 'appyter.ext.fsspec.sbfs.SBFSFileSystem', clobber=True)
fsspec.register_implementation('drs', 'appyter.ext.fsspec.drs.DRSFileSystem', clobber=True)

import importlib.util
if importlib.util.find_spec('s3fs') is not None:
  fsspec.register_implementation('s3', 'appyter.ext.fsspec.s3fs.S3FileSystemEx', clobber=True,
    errtxt='Install s3fs to access s3 (pip install appyter[production])')
