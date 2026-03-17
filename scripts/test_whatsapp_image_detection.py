#!/usr/bin/env python3
"""
WhatsApp Image Detection Test Script

This script helps verify that the WhatsApp Frida hook is properly detecting image messages.
Run this after starting the main system to check if images are being detected.

Usage:
    uv run python scripts/test_whatsapp_image_detection.py [DEVICE_ID]
    
Example:
    uv run python scripts/test_whatsapp_image_detection.py 4d0a4baf
"""

import os
import sys
import time
import sqlite3
import subprocess
from pathlib import Path

# Add module-core to path
project_root = os.path.abspath(os.path.join(os.path.dirname(__file__), '..'))
module_core_path = os.path.join(project_root, 'module-core', 'src')
if module_core_path not in sys.path:
    sys.path.append(module_core_path)

from aid_utils import logger


def get_device_id() -> str:
    """Get device ID from argument or environment."""
    if len(sys.argv) > 1:
        return sys.argv[1]
    return os.getenv("DEVICE_ID", "emulator-5554")


def run_adb_command(device_id: str, command: str, timeout: int = 10) -> tuple:
    """Run ADB command and return (stdout, stderr, returncode)."""
    cmd = ["adb"]
    if device_id:
        cmd.extend(["-s", device_id])
    cmd.extend(["shell", command])
    
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return result.stdout, result.stderr, result.returncode
    except Exception as e:
        return "", str(e), -1


def check_whatsapp_database(device_id: str):
    """Check WhatsApp msgstore.db for recent media messages."""
    logger.info(f"[{device_id}] Checking WhatsApp database for media messages...")
    
    # Try to pull the database
    db_path = "/data/user/0/com.whatsapp/databases/msgstore.db"
    local_db = "/tmp/msgstore_test.db"
    
    stdout, stderr, rc = run_adb_command(device_id, f"su -c 'cp {db_path} /data/local/tmp/msgstore.db' && chmod 644 /data/local/tmp/msgstore.db")
    if rc != 0:
        logger.warning(f"Failed to copy DB: {stderr}")
        return
    
    # Pull to local
    cmd = ["adb", "-s", device_id, "pull", "/data/local/tmp/msgstore.db", local_db]
    try:
        result = subprocess.run(cmd, capture_output=True, timeout=10)
        if result.returncode != 0:
            logger.warning(f"Failed to pull DB: {result.stderr}")
            return
    except Exception as e:
        logger.warning(f"Pull error: {e}")
        return
    
    try:
        conn = sqlite3.connect(local_db)
        cursor = conn.cursor()
        
        # First, check what columns exist in message_media table
        logger.info("[DB] Checking message_media table schema...")
        cursor.execute("PRAGMA table_info(message_media)")
        columns = cursor.fetchall()
        if columns:
            logger.info(f"[DB] message_media columns:")
            col_names = []
            for col in columns:
                col_names.append(col[1])
                logger.info(f"  - {col[1]} ({col[2]})")
            
            # Check for media-related columns
            media_cols = [c for c in col_names if 'file' in c.lower() or 'path' in c.lower() or 'url' in c.lower() or 'type' in c.lower()]
            if media_cols:
                logger.info(f"[DB] Media-related columns: {', '.join(media_cols)}")
        else:
            logger.warning("[DB] message_media table not found")
            return
        
        # Query based on available columns
        select_cols = "message_row_id"
        if "file_path" in col_names:
            select_cols += ", file_path"
        elif "filepath" in col_names:
            select_cols += ", filepath"
        
        if "media_url" in col_names:
            select_cols += ", media_url"
        elif "url" in col_names:
            select_cols += ", url"
        
        if "media_type" in col_names:
            select_cols += ", media_type"
        elif "mime_type" in col_names:
            select_cols += ", mime_type"
        
        if "file_size" in col_names:
            select_cols += ", file_size"
        
        # Try to query with available columns
        try:
            cursor.execute(f"""
                SELECT {select_cols}
                FROM message_media
                WHERE media_type LIKE '%image%' OR file_path LIKE '%WhatsApp Images%' OR mime_type LIKE '%image%'
                ORDER BY message_row_id DESC
                LIMIT 5
            """)
            
            rows = cursor.fetchall()
            if rows:
                logger.info(f"[DB] Found {len(rows)} recent image media entries:")
                for row in rows:
                    logger.info(f"  - {row}")
            else:
                logger.warning("[DB] No image media entries found with type filter")
                
                # Try without filter to see what's there
                cursor.execute(f"SELECT {select_cols} FROM message_media ORDER BY message_row_id DESC LIMIT 3")
                rows = cursor.fetchall()
                if rows:
                    logger.info(f"[DB] Recent message_media entries (any type):")
                    for row in rows:
                        logger.info(f"  - {row}")
        except Exception as e:
            logger.warning(f"[DB] Query failed: {e}")
            # Try simpler query
            try:
                cursor.execute("SELECT * FROM message_media ORDER BY message_row_id DESC LIMIT 3")
                rows = cursor.fetchall()
                if rows:
                    logger.info(f"[DB] Recent message_media entries:")
                    for row in rows:
                        logger.info(f"  - {row}")
            except Exception as e2:
                logger.error(f"[DB] Even simple query failed: {e2}")
        
        # Check recent messages
        logger.info("[DB] Checking recent messages...")
        cursor.execute("""
            SELECT _id, from_me, timestamp, text_data 
            FROM message 
            ORDER BY timestamp DESC 
            LIMIT 5
        """)
        
        rows = cursor.fetchall()
        if rows:
            logger.info(f"[DB] Found {len(rows)} recent messages:")
            for row in rows:
                text_preview = row[3][:50] if row[3] else "(no text)"
                logger.info(f"  - id={row[0]}, from_me={row[1]}, text={text_preview}")
        
        conn.close()
        
    except Exception as e:
        logger.error(f"[DB] Error: {e}")
    finally:
        # Cleanup
        if os.path.exists(local_db):
            os.remove(local_db)


def check_media_storage(device_id: str):
    """Check WhatsApp media storage directories."""
    logger.info(f"[{device_id}] Checking WhatsApp media storage...")
    
    media_paths = [
        "/sdcard/Android/media/com.whatsapp/WhatsApp/Media/WhatsApp Images",
        "/sdcard/WhatsApp/Media/WhatsApp Images",
        "/sdcard/WhatsApp/Media",
        "/sdcard/DCIM/WhatsApp",
    ]
    
    for path in media_paths:
        stdout, stderr, rc = run_adb_command(device_id, f"ls -lt {path} 2>/dev/null | head -5")
        if rc == 0 and stdout.strip():
            logger.info(f"[Storage] Found media in {path}:")
            for line in stdout.strip().split('\n')[:3]:
                logger.info(f"  {line}")
        else:
            logger.debug(f"[Storage] Not found: {path}")


def check_frida_logs(device_id: str):
    """Check if Frida is outputting image detection logs."""
    logger.info(f"[{device_id}] Checking for Frida image detection...")
    logger.info("Watch for these log patterns when receiving an image:")
    logger.info("  - [WA Listener] === New Message ===")
    logger.info("  - [WA Listener] message_type: 1 (or media)")
    logger.info("  - [WA Listener] isImage: True")
    logger.info("  - [WA Listener] IMAGE DETECTED: file_path=...")
    logger.info("  - [INCOMING IMAGE] com.whatsapp")
    logger.info("  - [Media] Auto-downloading image from:")
    logger.info("")
    logger.info("If you don't see these, the hook may not be detecting images.")


def test_media_detection(device_id: str):
    """Run all tests."""
    logger.info("=" * 60)
    logger.info("WhatsApp Image Detection Test")
    logger.info("=" * 60)
    logger.info(f"Device: {device_id}")
    logger.info("")
    
    # Check database
    check_whatsapp_database(device_id)
    logger.info("")
    
    # Check storage
    check_media_storage(device_id)
    logger.info("")
    
    # Frida logs info
    check_frida_logs(device_id)
    logger.info("")
    
    logger.info("=" * 60)
    logger.info("Test Complete")
    logger.info("=" * 60)
    logger.info("")
    logger.info("Next steps:")
    logger.info("1. Send an image to WhatsApp on this device")
    logger.info("2. Watch the main.py logs for image detection")
    logger.info("3. If not detected, check the Frida hook is loaded")
    logger.info("")
    logger.info("To enable image auto-echo, ensure .env has:")
    logger.info("  MEDIA_AUTO_ECHO_ENABLED=1")
    logger.info("  MEDIA_PUSH_TO_DEVICE=1")


if __name__ == "__main__":
    device_id = get_device_id()
    test_media_detection(device_id)
