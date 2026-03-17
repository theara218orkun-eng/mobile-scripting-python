#!/bin/bash
# WhatsApp Image Database Diagnostic Script
# Run this to verify the database query works manually

DEVICE_ID="${1:-4d0a4baf}"

echo "============================================================"
echo "WhatsApp Image Database Diagnostic"
echo "============================================================"
echo "Device: $DEVICE_ID"
echo ""

echo "1. Checking if WhatsApp is installed..."
adb -s $DEVICE_ID shell pm list packages | grep -i whatsapp
if [ $? -ne 0 ]; then
    echo "ERROR: WhatsApp not found on device"
    exit 1
fi
echo "✓ WhatsApp found"
echo ""

echo "2. Checking database file exists..."
adb -s $DEVICE_ID shell su -c "ls -la /data/user/0/com.whatsapp/databases/msgstore.db"
if [ $? -ne 0 ]; then
    echo "ERROR: Cannot access WhatsApp database (need root)"
    exit 1
fi
echo "✓ Database accessible"
echo ""

echo "3. Checking message_media table schema..."
adb -s $DEVICE_ID shell su -c "sqlite3 /data/user/0/com.whatsapp/databases/msgstore.db '.schema message_media'" | head -20
echo ""

echo "4. Counting image entries in message_media..."
IMAGE_COUNT=$(adb -s $DEVICE_ID shell su -c "sqlite3 /data/user/0/com.whatsapp/databases/msgstore.db \"SELECT COUNT(*) FROM message_media WHERE mime_type LIKE '%image%'\"")
echo "Image entries found: $IMAGE_COUNT"
echo ""

echo "5. Showing recent image media entries (last 5)..."
adb -s $DEVICE_ID shell su -c "sqlite3 /data/user/0/com.whatsapp/databases/msgstore.db \"SELECT message_row_id, substr(file_path, 1, 60), mime_type, file_size FROM message_media WHERE mime_type LIKE '%image%' ORDER BY _id DESC LIMIT 5\""
echo ""

echo "6. Checking if message_media has message_row_id column..."
HAS_COL=$(adb -s $DEVICE_ID shell su -c "sqlite3 /data/user/0/com.whatsapp/databases/msgstore.db \"PRAGMA table_info(message_media)\" | grep message_row_id")
if [ -n "$HAS_COL" ]; then
    echo "✓ message_row_id column exists"
else
    echo "✗ message_row_id column NOT found!"
    echo "Available columns:"
    adb -s $DEVICE_ID shell su -c "sqlite3 /data/user/0/com.whatsapp/databases/msgstore.db 'PRAGMA table_info(message_media)'"
fi
echo ""

echo "7. Checking recent messages (last 5)..."
adb -s $DEVICE_ID shell su -c "sqlite3 /data/user/0/com.whatsapp/databases/msgstore.db \"SELECT _id, from_me, substr(text_data, 1, 50) FROM message ORDER BY timestamp DESC LIMIT 5\""
echo ""

echo "============================================================"
echo "Diagnostic Complete"
echo "============================================================"
echo ""
echo "If image entries are found above but Frida doesn't detect them,"
echo "the issue is with the Frida hook query execution."
echo ""
echo "If NO image entries are found, WhatsApp may store media differently"
echo "in your version - check alternative tables or storage locations."
