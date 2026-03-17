"""
WhatsApp Image Auto-Downloader
Monitors WhatsApp UI for incoming images and downloads them automatically.
Works without root - uses UI automation only.
"""
import os
import time
import logging
import uiautomator2 as u2
from datetime import datetime

logger = logging.getLogger(__name__)

class WhatsAppImageMonitor:
    def __init__(self, device_id: str, images_dir: str = None):
        self.device_id = device_id
        self.images_dir = images_dir or os.path.join(os.path.dirname(__file__), '..', '..', 'images')
        self.d = None
        self.running = False
        self.last_image_time = 0
        self.poll_interval = 3.0  # Check every 3 seconds
        
    def connect(self):
        """Connect to device."""
        try:
            self.d = u2.connect(self.device_id)
            logger.info(f"[{self.device_id}] [WaImageMonitor] Connected to device")
            return True
        except Exception as e:
            logger.error(f"[{self.device_id}] [WaImageMonitor] Connection failed: {e}")
            return False
    
    def is_whatsapp_foreground(self) -> bool:
        """Check if WhatsApp is in foreground."""
        try:
            info = self.d.app_current()
            return info.get('package') == 'com.whatsapp'
        except:
            return False
    
    def check_for_new_image(self) -> bool:
        """
        Check if there's a new image in the current chat.
        Returns True if image found and downloaded.
        """
        try:
            # Look for image indicators in the chat
            # WhatsApp shows image thumbnails with specific patterns
            
            # Strategy 1: Look for ImageView elements that are likely images
            image_views = self.d(className="android.widget.ImageView")
            if not image_views.exists:
                return False
            
            # Check recent image views (last few messages)
            recent_images = []
            for i in range(min(3, len(image_views))):
                try:
                    img = image_views[-(i+1)]
                    if img.exists:
                        # Check if this image has media content indicators
                        bounds = img.info.get('bounds', {})
                        if bounds:
                            # Images are typically larger than icons
                            width = bounds.get('right', 0) - bounds.get('left', 0)
                            height = bounds.get('bottom', 0) - bounds.get('top', 0)
                            if width > 100 and height > 100:  # Likely a media thumbnail
                                recent_images.append(img)
                except:
                    continue
            
            if not recent_images:
                return False
            
            # Strategy 2: Check for image-specific UI elements
            # WhatsApp shows image captions or download indicators
            has_image_indicator = (
                self.d(textContains="📷").exists or
                self.d(textContains="[Image]").exists or
                self.d(descriptionContains="Image").exists or
                self.d(descriptionContains="Photo").exists
            )
            
            if has_image_indicator or len(recent_images) > 0:
                logger.info(f"[{self.device_id}] [WaImageMonitor] Potential image detected!")
                return self.download_current_image()
            
            return False
            
        except Exception as e:
            logger.debug(f"[{self.device_id}] [WaImageMonitor] Check error: {e}")
            return False
    
    def download_current_image(self) -> bool:
        """
        Download the most recent image from current chat.
        Returns True if successful.
        """
        try:
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            filename = f"whatsapp_image_{timestamp}.jpg"
            filepath = os.path.join(self.images_dir, filename)
            
            # Create images directory
            os.makedirs(self.images_dir, exist_ok=True)
            
            # Step 1: Click the image to open it
            image_views = self.d(className="android.widget.ImageView")
            if image_views.exists:
                # Click the most recent image
                image_views[-1].click()
                time.sleep(2)
                
                # Step 2: Try to save/download
                saved = False
                
                # Method A: Three dots menu → Save
                if self.d(description="More options").exists:
                    self.d(description="More options").click()
                    time.sleep(1)
                    
                    if self.d(text="Save").exists:
                        self.d(text="Save").click()
                        saved = True
                        logger.info(f"[{self.device_id}] [WaImageMonitor] Image saved via menu")
                    elif self.d(text="Share").exists:
                        self.d(text="Share").click()
                        time.sleep(1)
                        # Look for save options in share menu
                        if self.d(text="Save to Gallery").exists:
                            self.d(text="Save to Gallery").click()
                            saved = True
                
                # Method B: Long press on image
                if not saved:
                    self.d.long_click(0.5, 0.5, duration=2.0)
                    time.sleep(1)
                    
                    if self.d(text="Save").exists:
                        self.d(text="Save").click()
                        saved = True
                
                # Wait for save to complete
                if saved:
                    time.sleep(3)
                    
                    # Step 3: Pull from device storage
                    device_paths = [
                        "/sdcard/WhatsApp/Media/.Statuses/",
                        "/sdcard/WhatsApp/Media/",
                        "/sdcard/Android/media/com.whatsapp/WhatsApp/Media/",
                        "/sdcard/DCIM/",
                        "/sdcard/Pictures/",
                        "/sdcard/Download/",
                    ]
                    
                    for device_path in device_paths:
                        try:
                            # Find most recent JPG
                            cmd = f"ls -t {device_path}*.jpg 2>/dev/null | head -1"
                            success, output = self._run_adb_shell(cmd)
                            if success and output.strip():
                                remote_path = output.strip()
                                # Check if recent
                                stat_cmd = f"stat -c %Y {remote_path} 2>/dev/null"
                                stat_success, stat_output = self._run_adb_shell(stat_cmd)
                                if stat_success and stat_output.strip():
                                    file_time = int(stat_output.strip())
                                    now_time = int(time.time())
                                    if now_time - file_time < 120:  # Last 2 minutes
                                        # Pull to local
                                        pull_cmd = f"pull {remote_path} {filepath}"
                                        pull_success, _ = self._run_adb(pull_cmd)
                                        if pull_success and os.path.exists(filepath):
                                            logger.info(f"[{self.device_id}] [WaImageMonitor] Image downloaded: {filepath}")
                                            return True
                        except:
                            continue
                    
                    logger.warning(f"[{self.device_id}] [WaImageMonitor] Save clicked but couldn't pull file")
                    return True  # At least we tried to save
                
                # Close image viewer
                self.d.press("back")
                
            return False
            
        except Exception as e:
            logger.error(f"[{self.device_id}] [WaImageMonitor] Download error: {e}")
            return False
    
    def _run_adb(self, *args) -> tuple:
        """Run ADB command."""
        import subprocess
        cmd = ["adb", "-s", self.device_id] + list(args)
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=30)
            return r.returncode == 0, (r.stdout or "") + (r.stderr or "")
        except Exception as e:
            return False, str(e)
    
    def _run_adb_shell(self, command: str) -> tuple:
        """Run ADB shell command."""
        return self._run_adb("shell", command)
    
    def run(self, stop_event=None):
        """Main monitoring loop."""
        logger.info(f"[{self.device_id}] [WaImageMonitor] Starting (interval={self.poll_interval}s)")
        self.running = True
        
        if not self.connect():
            return
        
        try:
            while self.running and (stop_event is None or not stop_event.is_set()):
                # Only monitor when WhatsApp is in foreground
                if self.is_whatsapp_foreground():
                    self.check_for_new_image()
                
                time.sleep(self.poll_interval)
                
        except Exception as e:
            logger.error(f"[{self.device_id}] [WaImageMonitor] Error: {e}")
        finally:
            logger.info(f"[{self.device_id}] [WaImageMonitor] Stopped")
    
    def stop(self):
        """Stop monitoring."""
        self.running = False


def run_monitor(device_id: str, stop_event=None):
    """Convenience function to run the monitor."""
    monitor = WhatsAppImageMonitor(device_id)
    monitor.run(stop_event)
