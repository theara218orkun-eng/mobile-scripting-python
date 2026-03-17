"""
Media Downloader Utility

Handles downloading, validating, and cleaning up image files for auto-echo functionality.
Supports jpg, png, webp formats with automatic cleanup after 5 minutes.
"""
import os
import re
import shutil
import threading
import time
from datetime import datetime, timedelta
from pathlib import Path
from typing import Optional, Tuple
from urllib.parse import urlparse

import requests
from aid_utils import logger

# Supported image MIME types and extensions
SUPPORTED_MIME_TYPES = {
    "image/jpeg": ".jpg",
    "image/jpg": ".jpg",
    "image/png": ".png",
    "image/webp": ".webp",
}

SUPPORTED_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}

# Cleanup TTL in seconds (5 minutes)
MEDIA_CLEANUP_TTL = int(os.getenv("MEDIA_CLEANUP_TTL", "300"))

# Temporary storage directory
MEDIA_TEMP_DIR = os.getenv(
    "MEDIA_TEMP_DIR",
    os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(__file__))), "media_cache")
)

# Track downloaded files for cleanup: {file_path -> expiry_timestamp}
_downloaded_files: dict = {}
_files_lock = threading.Lock()
_cleanup_thread: Optional[threading.Thread] = None


def _ensure_temp_dir() -> str:
    """Ensure the temporary media directory exists."""
    os.makedirs(MEDIA_TEMP_DIR, exist_ok=True)
    return MEDIA_TEMP_DIR


def _generate_filename(url: str, mime_type: Optional[str] = None) -> str:
    """
    Generate a unique filename for the downloaded media.
    
    Args:
        url: Source URL of the media
        mime_type: Optional MIME type for extension hint
        
    Returns:
        Unique filename with appropriate extension
    """
    # Try to extract extension from URL
    parsed = urlparse(url)
    path = parsed.path
    ext = os.path.splitext(path)[1].lower()
    
    # Validate extension from URL
    if ext not in SUPPORTED_EXTENSIONS:
        # Fall back to MIME type
        if mime_type and mime_type in SUPPORTED_MIME_TYPES:
            ext = SUPPORTED_MIME_TYPES[mime_type]
        else:
            # Default to .jpg if unknown
            ext = ".jpg"
    
    # Generate unique filename using timestamp and hash
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    url_hash = hash(url) & 0xFFFFFFFF
    filename = f"media_{timestamp}_{url_hash}{ext}"
    
    return filename


def _validate_image_file(file_path: str) -> Tuple[bool, Optional[str]]:
    """
    Validate that a file is a valid image of supported type.
    
    Args:
        file_path: Path to the file to validate
        
    Returns:
        Tuple of (is_valid, error_message)
    """
    if not os.path.exists(file_path):
        return False, "File does not exist"
    
    # Check file extension
    ext = os.path.splitext(file_path)[1].lower()
    if ext not in SUPPORTED_EXTENSIONS:
        return False, f"Unsupported file extension: {ext}"
    
    # Check file size (must be > 0 and < 50MB)
    file_size = os.path.getsize(file_path)
    if file_size == 0:
        return False, "File is empty"
    if file_size > 50 * 1024 * 1024:  # 50MB limit
        return False, "File too large (>50MB)"
    
    # Validate magic bytes for image formats
    try:
        with open(file_path, "rb") as f:
            header = f.read(12)
            
        if ext in {".jpg", ".jpeg"}:
            if not header.startswith(b"\xFF\xD8\xFF"):
                return False, "Invalid JPEG header"
        elif ext == ".png":
            if not header.startswith(b"\x89PNG\r\n\x1a\n"):
                return False, "Invalid PNG header"
        elif ext == ".webp":
            if not header.startswith(b"RIFF") or header[8:12] != b"WEBP":
                return False, "Invalid WebP header"
    except Exception as e:
        return False, f"Error reading file: {e}"
    
    return True, None


def download_image(url: str, filename: Optional[str] = None) -> Tuple[Optional[str], Optional[str]]:
    """
    Download an image from URL to temporary storage.
    
    Args:
        url: URL of the image to download
        filename: Optional custom filename (auto-generated if not provided)
        
    Returns:
        Tuple of (file_path, error_message)
        - On success: (absolute_path, None)
        - On failure: (None, error_description)
    """
    if not url:
        return None, "URL is empty"
    
    # Validate URL scheme
    if not url.startswith(("http://", "https://")):
        return None, "Invalid URL scheme (must be http or https)"
    
    temp_dir = _ensure_temp_dir()
    
    try:
        logger.info(f"[MediaDownloader] Downloading image from: {url[:80]}...")
        
        # Download with timeout
        response = requests.get(url, stream=True, timeout=30)
        response.raise_for_status()
        
        # Get MIME type from headers
        mime_type = response.headers.get("Content-Type", "")
        
        # Generate filename if not provided
        if not filename:
            filename = _generate_filename(url, mime_type)
        
        file_path = os.path.join(temp_dir, filename)
        
        # Save file
        with open(file_path, "wb") as f:
            shutil.copyfileobj(response.raw, f)
        
        # Validate downloaded file
        is_valid, error = _validate_image_file(file_path)
        if not is_valid:
            os.remove(file_path)
            return None, f"Invalid image file: {error}"
        
        # Register for cleanup
        expiry = time.time() + MEDIA_CLEANUP_TTL
        with _files_lock:
            _downloaded_files[file_path] = expiry
        
        logger.info(f"[MediaDownloader] Image downloaded successfully: {file_path}")
        return file_path, None
        
    except requests.exceptions.Timeout:
        logger.error(f"[MediaDownloader] Download timeout: {url}")
        return None, "Download timeout"
    except requests.exceptions.RequestException as e:
        logger.error(f"[MediaDownloader] Download failed: {e}")
        return None, f"Download error: {str(e)}"
    except Exception as e:
        logger.error(f"[MediaDownloader] Unexpected error: {e}")
        return None, f"Unexpected error: {str(e)}"


def download_from_local(local_path: str, filename: Optional[str] = None) -> Tuple[Optional[str], Optional[str]]:
    """
    Copy a local image file to temporary storage.
    
    Args:
        local_path: Local file path of the image
        filename: Optional custom filename (auto-generated if not provided)
        
    Returns:
        Tuple of (file_path, error_message)
    """
    if not local_path:
        return None, "Local path is empty"
    
    if not os.path.exists(local_path):
        return None, "Local file does not exist"
    
    # Validate source file
    is_valid, error = _validate_image_file(local_path)
    if not is_valid:
        return None, f"Invalid source image: {error}"
    
    temp_dir = _ensure_temp_dir()
    
    # Generate filename if not provided
    if not filename:
        basename = os.path.basename(local_path)
        ext = os.path.splitext(basename)[1].lower()
        if ext in SUPPORTED_EXTENSIONS:
            filename = _generate_filename(f"file://{local_path}", None)
        else:
            filename = basename
    
    file_path = os.path.join(temp_dir, filename)
    
    try:
        # Copy file to temp directory
        shutil.copy2(local_path, file_path)
        
        # Register for cleanup
        expiry = time.time() + MEDIA_CLEANUP_TTL
        with _files_lock:
            _downloaded_files[file_path] = expiry
        
        logger.info(f"[MediaDownloader] Image copied to temp: {file_path}")
        return file_path, None
        
    except Exception as e:
        logger.error(f"[MediaDownloader] Copy failed: {e}")
        if os.path.exists(file_path):
            os.remove(file_path)
        return None, f"Copy error: {str(e)}"


def cleanup_expired_files() -> int:
    """
    Remove all expired files from temporary storage.
    
    Returns:
        Number of files cleaned up
    """
    cleaned = 0
    now = time.time()
    
    with _files_lock:
        expired = [
            path for path, expiry in _downloaded_files.items()
            if expiry <= now
        ]
        
        for path in expired:
            try:
                if os.path.exists(path):
                    os.remove(path)
                    logger.debug(f"[MediaDownloader] Cleaned up expired file: {path}")
                del _downloaded_files[path]
                cleaned += 1
            except Exception as e:
                logger.error(f"[MediaDownloader] Failed to cleanup {path}: {e}")
    
    if cleaned > 0:
        logger.info(f"[MediaDownloader] Cleaned up {cleaned} expired file(s)")
    
    return cleaned


def cleanup_all_files() -> int:
    """
    Remove all tracked files from temporary storage.
    
    Returns:
        Number of files cleaned up
    """
    cleaned = 0
    
    with _files_lock:
        paths = list(_downloaded_files.keys())
        
        for path in paths:
            try:
                if os.path.exists(path):
                    os.remove(path)
                del _downloaded_files[path]
                cleaned += 1
            except Exception as e:
                logger.error(f"[MediaDownloader] Failed to cleanup {path}: {e}")
    
    logger.info(f"[MediaDownloader] Cleaned up all {cleaned} file(s)")
    return cleaned


def _cleanup_loop():
    """Background thread for periodic cleanup of expired files."""
    logger.info("[MediaDownloader] Cleanup thread started")
    
    while True:
        time.sleep(60)  # Run cleanup every minute
        try:
            cleanup_expired_files()
        except Exception as e:
            logger.error(f"[MediaDownloader] Cleanup error: {e}")


def start_cleanup_thread():
    """Start the background cleanup thread if not already running."""
    global _cleanup_thread
    
    if _cleanup_thread and _cleanup_thread.is_alive():
        return
    
    _cleanup_thread = threading.Thread(target=_cleanup_loop, daemon=True)
    _cleanup_thread.start()


def get_file_path(file_id: str) -> Optional[str]:
    """
    Get the absolute path for a tracked file by its ID (filename).
    
    Args:
        file_id: Filename or relative path
        
    Returns:
        Absolute path if tracked and exists, None otherwise
    """
    # If already absolute and exists, return it
    if os.path.isabs(file_id) and os.path.exists(file_id):
        return file_id
    
    # Check in temp directory
    temp_dir = _ensure_temp_dir()
    file_path = os.path.join(temp_dir, file_id)
    
    if os.path.exists(file_path):
        return file_path
    
    return None


def is_supported_image_url(url: str) -> bool:
    """
    Check if a URL likely points to a supported image.
    
    Args:
        url: URL to check
        
    Returns:
        True if URL appears to be a supported image
    """
    if not url:
        return False
    
    # Check extension in URL
    parsed = urlparse(url)
    ext = os.path.splitext(parsed.path)[1].lower()
    
    if ext in SUPPORTED_EXTENSIONS:
        return True
    
    # Check for common image URL patterns
    image_patterns = [
        r"/image/",
        r"/photo/",
        r"/media/",
        r"media_type=image",
        r"content_type=image",
    ]
    
    for pattern in image_patterns:
        if re.search(pattern, url, re.IGNORECASE):
            return True
    
    return False


def is_supported_image_mime(mime_type: str) -> bool:
    """
    Check if a MIME type is a supported image format.
    
    Args:
        mime_type: MIME type string
        
    Returns:
        True if MIME type is supported
    """
    if not mime_type:
        return False
    
    return mime_type.lower() in SUPPORTED_MIME_TYPES


# Initialize cleanup thread on module load
start_cleanup_thread()
