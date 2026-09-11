class NativeRuntimeConfigurationError(RuntimeError):
    """Raised when an explicitly requested native runtime setting is not applied."""


def configure_opencv_threads(requested_threads: int | None) -> int | None:
    """Apply an explicit process-wide OpenCV thread count, leaving defaults untouched."""
    if requested_threads is None:
        return None
    try:
        import cv2
    except ImportError as exc:
        raise NativeRuntimeConfigurationError(
            "OpenCV is required when OPENCV_NUM_THREADS is configured"
        ) from exc

    cv2.setNumThreads(requested_threads)
    applied_threads = int(cv2.getNumThreads())
    if applied_threads != requested_threads:
        raise NativeRuntimeConfigurationError(
            "OpenCV did not apply the configured OPENCV_NUM_THREADS value"
        )
    return applied_threads
