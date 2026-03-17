# WhatsApp Image Auto-Echo Feature - Fix Summary

## Problem
The image auto-download and echo feature was not working:
- Logs showed `isImage: false` for all messages
- Frida session kept detaching
- No image detection in WhatsApp messages

## Fixes Implemented

### 1. Fixed WhatsApp Frida Hook (wa_message_listener.js)

**File:** `module-core/src/hooks/modules/wa_message_listener.js`

**Changes:**
- Added `getMediaInfo()` function to query `message_media` table for media attachments
- Extract `file_path`, `media_url`, `media_type` from database
- Detect images by MIME type (`image/*`, `photo/*`) or file path patterns (`WhatsApp Images`, `.jpg`, `.png`, etc.)
- Added `message_row_id` tracking to link messages with their media
- Set `payload.media_url` and `payload.media_file_path` for auto-download
- Enhanced debug logging to show media detection status

**Key Code:**
```javascript
// Query message_media table
function getMediaInfo(db, messageRowId) {
    let cursor = db.rawQuery(
        "SELECT file_path, media_url, media_type, file_size FROM message_media WHERE message_row_id = ? ORDER BY _id DESC LIMIT 1",
        ...
    );
    // Detect image by type or path
    isImage = mediaType.indexOf("image") !== -1 || 
              filePath.indexOf("WhatsApp Images") !== -1;
}
```

### 2. Added Frida Session Reconnection Logic

**File:** `module-core/src/frida_core/device_worker.py`

**Changes:**
- Added `_script_ready` flag to track script state
- Added `_attach_retry_count` to track reconnection attempts
- Implemented `_ensure_script_ready()` method with automatic reconnection
- Updated `run()` loop to detect session detachment and trigger reconnection
- Added periodic health checks to maintain session stability

**Key Features:**
- Automatically re-attaches when session detaches
- Retries up to 3 times before giving up
- Cleans up old session/script before re-attaching
- Logs reconnection attempts for debugging

**Key Code:**
```python
def _ensure_script_ready(self, max_retries: int = 3) -> bool:
    """Ensure Frida script is attached and ready with reconnection logic."""
    if self.script and self._script_ready and self.session and not self.session.is_detached:
        return True
    
    for attempt in range(max_retries):
        # Clean up old session
        # Find process and re-attach
        # Load script and configure
        # Verify session is stable
```

### 3. Updated WhatsApp Service

**File:** `module-core/src/services/whatsapp_service.py`

**Changes:**
- Added `device_file_path` parameter to `send_image()` method
- Uses device path if file was pushed via ADB, otherwise uses server path
- Updated docstring to document parameters

### 4. Updated Main Handler Registration

**File:** `src/main.py`

**Changes:**
- Updated `REPLY_WHATSAPP_IMAGE` handler to pass `device_file_path` parameter
- Ensures pushed files are used when available

### 5. Created Test Script

**File:** `scripts/test_whatsapp_image_detection.py`

**Purpose:**
- Check WhatsApp database for recent media messages
- Verify media storage directories
- Provide debugging guidance for image detection issues

**Usage:**
```bash
uv run python scripts/test_whatsapp_image_detection.py [DEVICE_ID]
```

## Configuration Required

Add these to `.env`:

```bash
# Enable auto-download and echo of incoming images
MEDIA_AUTO_ECHO_ENABLED=1

# Push file to device via ADB (required for device access)
MEDIA_PUSH_TO_DEVICE=1

# Device path for pushed media files
MEDIA_DEVICE_PATH=/sdcard/Download/media_cache

# Supported image types
MEDIA_SUPPORTED_TYPES=jpg,png,webp

# Cleanup TTL (5 minutes)
MEDIA_CLEANUP_TTL=300
```

## Expected Log Output (Working)

When an image is received:

```
[WA Listener] === New Message ===
[WA Listener] message_type: 1
[WA Listener] message_row_id: 12345
[WA Media] Found media: type=image/jpeg, isImage=True, path=/data/user/0/com.whatsapp/files/...
[WA Listener] Media detected: isImage=True, hasAttachment=True
[WA Listener] IMAGE DETECTED: file_path=/data/user/0/com.whatsapp/files/...
[INCOMING IMAGE] com.whatsapp | 855969623698 | Chat: Test User
[4d0a4baf] [Media] Auto-downloading image from: /data/user/0/com.whatsapp/files/...
[4d0a4baf] [Media] Downloaded to: ./media_cache/abc123.jpg
[4d0a4baf] [Media] Pushed to device: /sdcard/Download/media_cache/abc123.jpg
[4d0a4baf] [Reply queued] WhatsApp IMAGE: ./media_cache/abc123.jpg
[4d0a4baf] [Task] Sending WhatsApp image to 855969623698
[WhatsAppService] Sending image to '855969623698': /sdcard/Download/media_cache/abc123.jpg
[4d0a4baf] [WhatsAppService] Image sent successfully
```

## Troubleshooting

### Issue: Still seeing `isImage: false`

**Check:**
1. WhatsApp version - database schema may differ
2. Run test script: `uv run python scripts/test_whatsapp_image_detection.py [DEVICE_ID]`
3. Check if `message_media` table exists:
   ```bash
   adb shell su -c "sqlite3 /data/user/0/com.whatsapp/databases/msgstore.db '.schema message_media'"
   ```

### Issue: Session keeps detaching

**Check:**
1. Frida server version matches Frida client
2. App isn't crashing (check logcat)
3. Device isn't going to sleep
4. Reconnection logs should show: `[DeviceWorker] Re-attaching Frida script`

### Issue: Image not sending via UI automation

**Check:**
1. File was pushed to device: `adb shell ls /sdcard/Download/media_cache/`
2. WhatsApp UI selectors match your version
3. Check `_send_image()` logs for which step fails

## Testing Steps

1. **Enable media echo:**
   ```bash
   echo "MEDIA_AUTO_ECHO_ENABLED=1" >> .env
   echo "MEDIA_PUSH_TO_DEVICE=1" >> .env
   ```

2. **Restart Frida server:**
   ```bash
   adb -s [DEVICE_ID] shell pkill -f frida-server
   adb -s [DEVICE_ID] shell /data/local/tmp/frida-server &
   ```

3. **Run the system:**
   ```bash
   uv run python src/main.py
   ```

4. **Send an image to WhatsApp** and watch for the expected log output

5. **Verify image was echoed** by checking the recipient's WhatsApp

## Files Modified

1. `module-core/src/hooks/modules/wa_message_listener.js` - Media detection
2. `module-core/src/frida_core/device_worker.py` - Session reconnection
3. `module-core/src/services/whatsapp_service.py` - Device file path support
4. `src/main.py` - Handler registration update
5. `.env.example` - Added media configuration
6. `scripts/test_whatsapp_image_detection.py` - New test script

## Next Steps

If issues persist after these fixes:

1. **Check Frida hook is loading:**
   - Look for `[Frida] Hooks installed for com.whatsapp` in logs
   
2. **Verify database schema:**
   - Run test script to check `message_media` table structure
   
3. **Test with different WhatsApp versions:**
   - Some versions may have different table structures
   
4. **Enable debug logging:**
   - Add more `console.log()` statements in `wa_message_listener.js`
   
5. **Check ADB push permissions:**
   - Verify device allows writing to `/sdcard/Download/media_cache`
