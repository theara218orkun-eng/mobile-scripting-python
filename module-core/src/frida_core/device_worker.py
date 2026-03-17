"""
DeviceWorker: Frida script injection for multiple IM apps (WhatsApp, LINE, Messenger, etc.)
Based on reference: spawn -> attach -> load -> resume. Each worker handles one package.
Multiple workers on same device: use device-level lock to serialize Frida operations (spawn/attach).
"""
import os
import subprocess
import threading
import time
import base64
from typing import Any, Optional, Dict, Set
from queue import Queue

import frida

from aid_utils import logger
from processor.device_processor import get_device_processor
import uiautomator2 as u2
from services.whatsapp_service import whatsapp_service
from services.line_service import line_service
from services.messenger_service import messenger_service

# Attach-only: LINE detects ptrace and exits. Use Frida Gadget (see scripts/patch_line_for_spawn.md) for spawn.
_DEFAULT_ATTACH_ONLY: Set[str] = {"jp.naver.line.android"}
_ATTACH_ONLY_ENV = os.getenv("FRIDA_ATTACH_ONLY_PACKAGES", "")
_ATTACH_ONLY_PACKAGES: Set[str] = (
    {p.strip() for p in _ATTACH_ONLY_ENV.split(",") if p.strip()}
    if _ATTACH_ONLY_ENV
    else _DEFAULT_ATTACH_ONLY
)

ATTACH_ONLY_GLOBAL = os.getenv("frida_attach_only", "").lower() in ("1", "true", "yes")
ATTACH_WAIT_RETRY = 8
SPAWN_WAIT_SECONDS = int(os.getenv("frida_spawn_wait_seconds", "8")) # Spawn: wait after resume before attach (WhatsApp needs time to init)
DEVICE_GONE_SLEEP = int(os.getenv("frida_device_gone_sleep", "30")) # When device is disconnected, back off longer and throttle log spam
DEVICE_GONE_LOG_INTERVAL = int(os.getenv("frida_device_gone_log_interval", "60"))

# Per-device lock: Frida Device is not thread-safe for concurrent spawn/attach
_DEVICE_LOCKS: Dict[str, threading.Lock] = {}
_LOCKS_LOCK = threading.Lock()
# Throttle "Process enumeration failed" when device is gone (avoid log spam)
_LAST_ENUM_WARNING: Dict[str, float] = {}
_ENUM_WARNING_LOCK = threading.Lock()


def _sleep_interruptible(stop_event: threading.Event, seconds: float) -> bool:
    """Sleep for up to seconds, return True if stop was requested (caller should exit)."""
    for _ in range(int(seconds)):
        if stop_event.wait(1):
            return True
    return False


def _get_device_lock(device_id: str) -> threading.Lock:
    with _LOCKS_LOCK:
        if device_id not in _DEVICE_LOCKS:
            _DEVICE_LOCKS[device_id] = threading.Lock()
        return _DEVICE_LOCKS[device_id]


def _needs_attach_only(package: str) -> bool:
    return ATTACH_ONLY_GLOBAL or package in _ATTACH_ONLY_PACKAGES


def _find_process(device: Any, package: str) -> Optional[int]:
    """Find PID by package name. On Android, use enumerate_applications (identifier)
    since enumerate_processes returns display name, not package name."""
    try:
        # Method 1: enumerate_applications - identifier = package name, pid when running
        for app in device.enumerate_applications():
            if getattr(app, "identifier", None) == package and getattr(app, "pid", None):
                return app.pid
        # Method 2: Fallback - enumerate_processes (main process name may equal package on some devices)
        for p in device.enumerate_processes():
            if p.name == package or p.name.startswith(package + ":"):
                return p.pid
    except Exception as e:
        err_msg = str(e).lower()
        is_device_gone = any(
            p in err_msg for p in ("device is gone", "unable to connect", "connection refused", "device disconnected")
        )
        do_log = True
        if is_device_gone:
            key = getattr(device, "id", id(device))
            with _ENUM_WARNING_LOCK:
                now = time.time()
                if key in _LAST_ENUM_WARNING and (now - _LAST_ENUM_WARNING[key]) < DEVICE_GONE_LOG_INTERVAL:
                    do_log = False
                else:
                    _LAST_ENUM_WARNING[key] = now
        if do_log:
            logger.warning(f"Process enumeration failed: {e}")
    return None


def decode_message(content: Optional[str]) -> Optional[str]:
    if not content:
        return None
    try:
        return base64.b64decode(content).decode('utf-8')
    except Exception:
        return content


class DeviceWorker(threading.Thread):
    """
    Worker: one thread per device:package. Reference flow: spawn -> attach -> load -> resume.
    """
    def __init__(
        self,
        device: Any,
        bundle: str,
        target_package: str,
        incoming_queue: Queue,
        whatsapp_package_name: str = "com.whatsapp",
        pb_client: Any = None,
        device_id_override: str = None,
    ):
        super().__init__(daemon=True)
        self.device = device
        self.bundle = bundle
        self.target_package = target_package
        self.whatsapp_package_name = whatsapp_package_name
        self.line_package_name = "jp.naver.line.android"
        self.messenger_package_name = "com.facebook.orca"
        self.stop_event = threading.Event()
        self.script: Any = None
        self.session: Any = None
        self.is_ready = False
        self.incoming_queue = incoming_queue
        self.pb_client = pb_client
        self._script_ready = False  # Track script readiness for reconnection

        processor_id = device_id_override or self.device.id
        self.processor = get_device_processor(processor_id)
        self.outgoing_event = threading.Event()
        self.u2_device = None
        self._last_device_gone_log = 0.0
        self._recovered_from_device_gone = False
        self._attach_retry_count = 0  # Track reconnection attempts

        if self.target_package == self.whatsapp_package_name:
            logger.info(f"[{self.device.id}] Initialized worker for WhatsApp")
            self.processor.register_handler("REPLY_WHATSAPP", self._handle_whatsapp_reply_task)
            self.processor.register_handler("REPLY_WHATSAPP_GROUP", self._handle_whatsapp_group_reply_task)
            self.processor.register_handler("REPLY_WHATSAPP_GROUP_BATCH", self._handle_whatsapp_group_reply_batch_task)
            self.processor.register_handler("DOWNLOAD_IMAGE", self._handle_download_image_task)
            self.processor.set_worker(self)  # Set worker reference for script status checks
        elif self.target_package == self.line_package_name:
            logger.info(f"[{self.device.id}] Initialized worker for LINE")
            self.processor.register_handler("REPLY_LINE", self._handle_line_reply_task)
            self.processor.register_handler("DOWNLOAD_IMAGE", self._handle_download_image_task)
            self.processor.set_worker(self)
        elif self.target_package == self.messenger_package_name:
            logger.info(f"[{self.device.id}] Initialized worker for Messenger")
            self.processor.register_handler("REPLY_MESSENGER", self._handle_messenger_reply_task)
            self.processor.register_handler("DOWNLOAD_IMAGE", self._handle_download_image_task)
            self.processor.set_worker(self)

    def _ensure_script_ready(self, max_retries: int = 3) -> bool:
        """Ensure Frida script is attached and ready with reconnection logic."""
        if self.script and self._script_ready and self.session and not self.session.is_detached:
            return True
        
        logger.warning(f"[{self.device.id}] Script not ready or detached, attempting reconnection...")
        
        for attempt in range(max_retries):
            try:
                logger.info(f"[{self.device.id}] Re-attaching Frida script (attempt {attempt + 1}/{max_retries})")
                
                # Clean up old session/script
                if self.script:
                    try:
                        self.script.unload()
                    except Exception:
                        pass
                    self.script = None
                
                if self.session and not self.session.is_detached:
                    try:
                        self.session.detach()
                    except Exception:
                        pass
                    self.session = None
                
                self._script_ready = False
                
                # Find process and re-attach
                pid = _find_process(self.device, self.target_package)
                if not pid:
                    logger.warning(f"[{self.device.id}] Process not found for re-attach")
                    time.sleep(2)
                    continue
                
                self.session = self.device.attach(pid)
                self.script = self.session.create_script(self.bundle, runtime='v8')
                self.script.on('message', self.on_message)
                self.script.load()
                
                try:
                    self.script.exports.set_target_package(self.target_package)
                except Exception as e:
                    logger.warning(f"[{self.device.id}] set_target_package: {e}")
                
                time.sleep(2)  # Wait for script to initialize
                
                if self.session and not self.session.is_detached:
                    self._script_ready = True
                    self.is_ready = True
                    logger.info(f"[{self.device.id}] Script re-attached successfully")
                    self._attach_retry_count = 0
                    return True
                    
            except Exception as e:
                logger.error(f"[{self.device.id}] Re-attach attempt {attempt + 1} failed: {e}")
                self._script_ready = False
                time.sleep(3)
        
        self._attach_retry_count += 1
        logger.error(f"[{self.device.id}] Script not ready after {max_retries} retries")
        return False

    def _get_processor_client(self) -> Optional[Any]:
        """Get ProcessorClient instance for sending messages back to processor."""
        try:
            from clients.processor_client import ProcessorClient
            processor_url = os.getenv("PROCESSOR_URL") or os.getenv("processor_url") or ""
            processor_secret = os.getenv("PROCESSOR_API_SECRET") or os.getenv("processor_api_secret")
            if processor_url:
                return ProcessorClient(api_url=processor_url, api_secret=processor_secret)
        except Exception as e:
            logger.debug(f"[_get_processor_client] Error: {e}")
        return None

    def _handle_download_image_task(self, payload: Dict[str, Any]) -> None:
        try:
            package = self.target_package
            logger.info(f"[{self.device.id}] [Task] Downloading image for {package}")
            logger.info(f"[{self.device.id}] [Task] Payload: phone={payload.get('phone')}, is_group={payload.get('is_group')}, group_name={payload.get('group_name')}")

            downloaded_path = None
            image_file_path = None

            # 1. Direct file copy approach - WhatsApp already downloads images
            if package == self.whatsapp_package_name:
                logger.info(f"[{self.device.id}] Using direct file copy approach")
                
                # Try multiple possible paths for WhatsApp images
                possible_paths = [
                    "/sdcard/Android/media/com.whatsapp/WhatsApp/Media/WhatsApp Images",
                    "/sdcard/WhatsApp/Media/WhatsApp Images",
                    "/sdcard/WhatsApp/Media",
                    "/sdcard/DCIM/WhatsApp",
                    "/data/user/0/com.whatsapp/files",
                ]
                
                for base_path in possible_paths:
                    logger.info(f"[{self.device.id}] Checking: {base_path}")
                    result = subprocess.run(
                        ["adb", "-s", self.processor.device_id, "shell", "ls", "-t", base_path],
                        capture_output=True, text=True, timeout=5
                    )
                    if result.returncode == 0 and result.stdout.strip():
                        files = [f for f in result.stdout.strip().split("\n") if f.endswith((".jpg", ".jpeg", ".png", ".webp"))]
                        if files:
                            latest_file = files[0]
                            image_file_path = f"{base_path}/{latest_file}"
                            downloaded_path = image_file_path
                            logger.info(f"[{self.device.id}] ✓ Found image: {image_file_path}")
                            break
                
                # If still no image, try to get from WhatsApp database using Frida
                if not image_file_path:
                    logger.info(f"[{self.device.id}] No image found in storage, checking Frida message_media table...")
                    
                    # Get the file_path from the last message_media entry
                    result = subprocess.run(
                        ["adb", "-s", self.processor.device_id, "shell", 
                         "sqlite3", "/data/user/0/com.whatsapp/databases/msgstore.db",
                         "SELECT file_path FROM message_media WHERE file_path IS NOT NULL AND file_path != '' ORDER BY message_row_id DESC LIMIT 1"],
                        capture_output=True, text=True, timeout=5
                    )
                    if result.returncode == 0 and result.stdout.strip():
                        db_file_path = result.stdout.strip()
                        logger.info(f"[{self.device.id}] Found file_path in DB: {db_file_path}")
                        
                        # Try different base paths for the DB file_path
                        db_base_paths = [
                            "/data/user/0/com.whatsapp/files",
                            "/sdcard/Android/media/com.whatsapp",
                            "/sdcard/WhatsApp",
                        ]
                        for base in db_base_paths:
                            full_path = f"{base}/{db_file_path}"
                            check_result = subprocess.run(
                                ["adb", "-s", self.processor.device_id, "shell", "test", "-f", full_path, "&& echo exists"],
                                capture_output=True, text=True, timeout=3
                            )
                            if "exists" in check_result.stdout:
                                image_file_path = full_path
                                downloaded_path = image_file_path
                                logger.info(f"[{self.device.id}] ✓ Found image via DB: {image_file_path}")
                                break
                
                # Last resort: UI approach
                if not image_file_path:
                    logger.info(f"[{self.device.id}] No image found, trying UI approach...")
                    
                    d = self._connect_u2()
                    if d:
                        d.app_start(package, stop=False)
                        time.sleep(2)
                        
                        phone = payload.get("phone")
                        if phone:
                            cmd = ["adb", "-s", self.processor.device_id, "shell", "am", "start", "-n", "com.whatsapp/.Main", "-a", "android.intent.action.VIEW", "-d", f"https://api.whatsapp.com/send?phone={phone}"]
                            subprocess.run(cmd, capture_output=True, timeout=5)
                            time.sleep(2)
                            d.press("back")
                            time.sleep(1)
                        
                        images = d(className="android.widget.ImageView")
                        if images.exists:
                            for i in range(min(3, images.count)):
                                idx = images.count - 1 - i
                                try:
                                    bounds = images[idx].info.get("bounds", {})
                                    if bounds:
                                        w = bounds.get("right", 0) - bounds.get("left", 0)
                                        h = bounds.get("bottom", 0) - bounds.get("top", 0)
                                        if w >= 100 and h >= 100:
                                            images[idx].click()
                                            time.sleep(2)
                                            
                                            if d(description="More options").exists:
                                                d(description="More options").click()
                                                time.sleep(1)
                                                if d(text="Save").exists:
                                                    d(text="Save").click()
                                                    time.sleep(3)
                                                    
                                                    # Check storage again after save
                                                    for base_path in ["/sdcard/Android/media/com.whatsapp/WhatsApp/Media/WhatsApp Images", "/sdcard/WhatsApp/Media/WhatsApp Images"]:
                                                        result = subprocess.run(
                                                            ["adb", "-s", self.processor.device_id, "shell", "ls", "-t", base_path],
                                                            capture_output=True, text=True, timeout=5
                                                        )
                                                        if result.returncode == 0 and result.stdout.strip():
                                                            files = [f for f in result.stdout.strip().split("\n") if f.endswith((".jpg", ".jpeg", ".png", ".webp"))]
                                                            if files:
                                                                image_file_path = f"{base_path}/{files[0]}"
                                                                downloaded_path = image_file_path
                                                                logger.info(f"[{self.device.id}] ✓ Saved image: {image_file_path}")
                                                                break
                                            break
                                except Exception as e:
                                    logger.debug(f"[{self.device.id}] Click failed: {e}")
                                    continue
                            
                            d.press("back")

            elif package == self.line_package_name:
                group_name = payload.get("group_name")
                d = self._connect_u2()
                if d:
                    from services.line_service import line_service
                    d.app_start(package, stop=False)
                    if line_service._navigate_to_chat(d, group_name):
                        images = d(className="android.widget.ImageView")
                        if images.exists:
                            images[-1].click()
                            time.sleep(2)
                            save_btn = d(description="Save") or d(text="Save")
                            if save_btn.exists:
                                save_btn.click()
                                logger.info(f"[{self.device.id}] LINE Image saved")
                                time.sleep(2)
                                result = subprocess.run(
                                    ["adb", "-s", self.processor.device_id, "shell", "ls", "-t", "/sdcard/Pictures/LINE/"],
                                    capture_output=True, text=True, timeout=5
                                )
                                if result.returncode == 0 and result.stdout.strip():
                                    latest_file = result.stdout.strip().split("\n")[0]
                                    if latest_file.endswith((".jpg", ".jpeg", ".png", ".webp")):
                                        image_file_path = f"/sdcard/Pictures/LINE/{latest_file}"
                                        downloaded_path = image_file_path
                                        logger.info(f"[{self.device.id}] Found saved LINE image: {image_file_path}")

                            time.sleep(1)
                            d.press("back")

            # 2. If there's a reply message, handle it too
            reply_msg = payload.get("reply_message")
            if reply_msg:
                if package == self.whatsapp_package_name:
                    phone = payload.get("phone")
                    if phone:
                        self._handle_whatsapp_reply_task({"phone": phone, "message": reply_msg})
                    else:
                        self._handle_whatsapp_group_reply_task({"group_name": payload.get("group_name"), "message": reply_msg})
                elif package == self.line_package_name:
                    self._handle_line_reply_task({"group_name": payload.get("group_name"), "message": reply_msg})

            # 3. Send downloaded image back to processor (with base64 content if found)
            processor_client = self._get_processor_client()
            if processor_client:
                image_data_base64 = None
                if image_file_path:
                    # Pull image and encode as base64
                    try:
                        logger.info(f"[{self.device.id}] Encoding image to base64: {image_file_path}")
                        result = subprocess.run(
                            ["adb", "-s", self.processor.device_id, "shell", "base64", image_file_path],
                            capture_output=True, text=True, timeout=30
                        )
                        if result.returncode == 0:
                            image_data_base64 = result.stdout.strip()
                            logger.info(f"[{self.device.id}] Image encoded to base64 ({len(image_data_base64)} chars)")
                        else:
                            logger.error(f"[{self.device.id}] base64 command failed: {result.stderr[:200]}")
                    except Exception as e:
                        logger.warning(f"[{self.device.id}] Failed to encode image: {e}")

                image_payload = {
                    "type": "DOWNLOADED_IMAGE",
                    "platform": "whatsapp" if package == self.whatsapp_package_name else "line" if package == self.line_package_name else "messenger",
                    "device_id": self.processor.device_id,
                    "service": os.getenv("service_name"),
                    "image_path": downloaded_path,
                    "image_data": image_data_base64,
                    "chat": payload.get("chat_id", payload.get("group_name", "")),
                    "user_info": {
                        "phone": payload.get("phone", ""),
                        "username": payload.get("group_name", ""),
                    },
                }
                logger.info(f"[{self.device.id}] Sending DOWNLOADED_IMAGE to processor: path={downloaded_path}, has_data={image_data_base64 is not None}")
                processor_client.send_message(image_payload)
                logger.info(f"[{self.device.id}] [Auto-download] Sent image to processor: {downloaded_path or 'N/A'}")

        except Exception as e:
            logger.error(f"[{self.device.id}] Download Image Handler Error: {e}")
            import traceback
            logger.error(traceback.format_exc())
            raise


    def run(self) -> None:
        worker_node = f"{self.device.id}:{self.target_package}"
        logger.info(f"[{worker_node}] Worker started for {self.device.name} targeting {self.target_package}")

        while not self.stop_event.is_set():
            self.session = None
            self.script = None
            self.is_ready = False
            self._script_ready = False

            try:
                spawned_pid = None  # Set only when we spawn (need to resume)
                device_lock = _get_device_lock(self.device.id)
                with device_lock:
                    if _needs_attach_only(self.target_package):
                        pid = _find_process(self.device, self.target_package)
                        if not pid:
                            logger.info(f"[{worker_node}] Attach-only: {self.target_package} not running. Retrying in {ATTACH_WAIT_RETRY}s...")
                            if _sleep_interruptible(self.stop_event, ATTACH_WAIT_RETRY):
                                break
                            continue
                        logger.info(f"[{worker_node}] Found {self.target_package} (pid={pid}). Attaching...")
                        self.session = self.device.attach(pid)
                    else:
                        # Spawn path: spawn -> resume first -> wait -> attach -> load hook
                        # (attach before resume can trigger app anti-tamper; hook after app starts)
                        existing = _find_process(self.device, self.target_package)
                        if existing:
                            try:
                                self.device.kill(existing)
                                if _sleep_interruptible(self.stop_event, 2):
                                    continue
                            except Exception:
                                pass
                        spawned_pid = self.device.spawn([self.target_package])
                        self.device.resume(spawned_pid)
                        logger.info(f"[{worker_node}] Spawned and resumed (pid={spawned_pid}), waiting {SPAWN_WAIT_SECONDS}s for app to start...")
                        if _sleep_interruptible(self.stop_event, SPAWN_WAIT_SECONDS):
                            continue
                        pid = _find_process(self.device, self.target_package)
                        for retry in range(3):
                            if pid:
                                break
                            if self.stop_event.is_set():
                                break
                            logger.info(f"[{worker_node}] Process not ready, retry {retry + 1}/3 in 3s...")
                            if _sleep_interruptible(self.stop_event, 3):
                                break
                            pid = _find_process(self.device, self.target_package)
                        if not pid:
                            raise RuntimeError(f"Process {self.target_package} not found after spawn")
                        self.session = self.device.attach(pid)

                    self.script = self.session.create_script(self.bundle, runtime='v8')
                    self.script.on('message', self.on_message)
                    self.script.load()

                    try:
                        self.script.exports.set_target_package(self.target_package)
                        logger.info(f"[{worker_node}] Script configured for {self.target_package}")
                    except Exception as e:
                        logger.warning(f"[{worker_node}] set_target_package: {e}")

                    self.is_ready = True
                    self._script_ready = True
                    self.processor.start()

                # After successful respawn from device gone: bring LINE to foreground
                if self._recovered_from_device_gone:
                    self._recovered_from_device_gone = False
                    try:
                        d = self._connect_u2()
                        if d:
                            d.app_start(self.line_package_name, stop=False)
                            logger.info(f"[{worker_node}] LINE brought to foreground after reconnect")
                    except Exception as ex:
                        logger.warning(f"[{worker_node}] Could not bring LINE to foreground: {ex}")

                # Monitor loop with reconnection support
                while not self.stop_event.is_set():
                    # Check for session detachment
                    if not self.session or self.session.is_detached:
                        logger.warning(f"[{worker_node}] Session detached, attempting reconnection...")

                        # Try to re-attach using the reconnection logic
                        if self._ensure_script_ready(max_retries=3):
                            logger.info(f"[{worker_node}] Reconnection successful, continuing monitoring")
                            continue
                        else:
                            logger.warning(f"[{worker_node}] Reconnection failed, will re-spawn")
                            break

                    # Periodic health check (every 3 seconds for stability)
                    if not self._ensure_script_ready(max_retries=1):
                        logger.warning(f"[{worker_node}] Health check failed, breaking to re-spawn")
                        break

                    if self.stop_event.wait(3):  # Changed from 1 to 3 seconds for stability
                        break

            except Exception as e:
                err_msg = str(e).lower()
                is_device_gone = any(
                    p in err_msg for p in ("device is gone", "unable to connect", "connection refused", "device disconnected")
                )
                if is_device_gone:
                    now = time.time()
                    if now - self._last_device_gone_log >= DEVICE_GONE_LOG_INTERVAL:
                        logger.warning(
                            f"[{worker_node}] Device unavailable ({e}), retrying in {DEVICE_GONE_SLEEP}s..."
                        )
                        self._last_device_gone_log = now
                    if _sleep_interruptible(self.stop_event, DEVICE_GONE_SLEEP):
                        break
                    # Try to get fresh device; if still gone, exit so Supervisor restarts
                    try:
                        self.device = frida.get_device(self.device.id)
                        self._recovered_from_device_gone = True
                        logger.info(f"[{worker_node}] Device reconnected, retrying...")
                    except Exception:
                        logger.warning(f"[{worker_node}] Device still unavailable, exiting for Supervisor restart...")
                        break
                else:
                    logger.error(f"[{worker_node}] [Worker Error] {e}")
                    if not _needs_attach_only(self.target_package):
                        try:
                            self.device.kill(self.target_package)
                        except Exception:
                            pass
                        # "spawn already in progress": Frida needs time to clear state
                        err_lower = str(e).lower()
                        if "spawn already in progress" in err_lower:
                            logger.info(f"[{worker_node}] Waiting 8s for spawn state to clear...")
                            if _sleep_interruptible(self.stop_event, 8):
                                break
                        else:
                            if _sleep_interruptible(self.stop_event, 2):
                                break
                    else:
                        if _sleep_interruptible(self.stop_event, 2):
                            break
            finally:
                if self.session:
                    try:
                        self.session.detach()
                    except Exception:
                        pass

        logger.info(f"[{worker_node}] Worker stopped.")

    def on_message(self, message: Dict[str, Any], data: Any) -> None:
        if message['type'] == 'send':
            payload = message['payload']
            logger.debug(f"[{self.device.id}] [{self.target_package}] {payload}")
            if isinstance(payload, dict):
                msg_type = payload.get('type')
                if msg_type == 'INCOMING':
                    self._handle_incoming(payload)
                elif msg_type == 'DIRECT_IMAGE':
                    self._handle_direct_image(payload)
                elif msg_type == 'OUTGOING':
                    self.outgoing_event.set()
        elif message['type'] == 'error':
            logger.error(f"[{self.device.id}] [ERR] {message.get('stack', 'Unknown error')}")
        else:
            logger.debug(f"[{self.device.id}] [FRIDA] {message.get('payload', message)}")

    def _handle_direct_image(self, payload: Dict[str, Any]) -> None:
        """Handle direct image detection from message_media hook."""
        try:
            file_path = payload.get('file_path', '')
            message_row_id = payload.get('message_row_id', -1)
            
            if not file_path:
                logger.warning(f"[{self.device.id}] DIRECT_IMAGE without file_path")
                return
            
            logger.info(f"[{self.device.id}] [DIRECT_IMAGE] row_id={message_row_id}, path={file_path}")
            
            # Put into incoming queue with file_path for processing
            self.incoming_queue.put({
                "device_id": self.device.id,
                "package": self.target_package,
                "task": lambda: None,
                "desc": f"Direct image from {self.target_package}",
                "payload": {
                    "type": "INCOMING",
                    "message_type": "image",
                    "has_attachment": True,
                    "media_url": file_path,  # Use file_path as media_url
                    "media_file_path": file_path,
                    "content": "",  # No text content
                    "chat": {"uuid": "", "name": "", "type": "chat"},
                    "user_info": {"uuid": "", "username": "", "phone": ""},
                    "time": "",
                },
            })
        except Exception as e:
            logger.error(f"[{self.device.id}] [DirectImage Error] {e}")

    def _handle_incoming(self, payload: Dict[str, Any]) -> None:
        try:
            content = payload.get('content')
            has_attachment = payload.get('has_attachment', False)
            if content or has_attachment:
                self.incoming_queue.put({
                    "device_id": self.device.id,
                    "package": self.target_package,
                    "task": lambda: None,
                    "desc": f"Incoming from {self.target_package}",
                    "payload": payload,
                })
        except Exception as e:
            logger.error(f"[{self.device.id}] [Decode Error] {e}")

    def _connect_u2(self):
        if self.u2_device:
            return self.u2_device
        try:
            self.u2_device = u2.connect(self.processor.device_id)
            return self.u2_device
        except Exception as e:
            logger.error(f"[{self.device.id}] [U2] Connection failed: {e}")
            self.u2_device = None
            return None

    def _handle_whatsapp_reply_task(self, payload: Dict[str, Any]) -> None:
        try:
            phone = payload.get("phone")
            message = payload.get("message")
            logger.info(f"[{self.device.id}] [Task] Sending WhatsApp to {phone}")
            # Launch WhatsApp via intent first (ensures app in foreground)
            try:
                cmd = ["adb", "-s", self.processor.device_id, "shell", "am", "start", "-n", "com.whatsapp/.Main"]
                subprocess.run(cmd, capture_output=True, timeout=5)
                time.sleep(2)
            except Exception as e:
                logger.warning(f"[{self.device.id}] Intent launch: {e}")
            if self.script and self.is_ready:
                self.outgoing_event.clear()
                if hasattr(self.script, 'exports_sync'):
                    self.script.exports_sync.wa_send(phone, message)
                else:
                    self.script.exports.wa_send(phone, message)
                if not self.outgoing_event.wait(timeout=10):
                    logger.warning(f"[{self.device.id}] [Task] OUTGOING timeout")
            else:
                raise RuntimeError("Script not ready")
        except Exception as e:
            logger.error(f"[{self.device.id}] Handler Error: {e}")
            raise

    def _handle_whatsapp_group_reply_task(self, payload: Dict[str, Any]) -> None:
        try:
            # Launch WhatsApp via intent first
            try:
                subprocess.run(
                    ["adb", "-s", self.processor.device_id, "shell", "am", "start", "-n", "com.whatsapp/.Main"],
                    capture_output=True, timeout=5,
                )
                time.sleep(2)
            except Exception as e:
                logger.warning(f"[{self.device.id}] Intent launch: {e}")
            d = self._connect_u2()
            whatsapp_service.send_message(
                device_ip=self.processor.device_id,
                group_name=payload.get("group_name"),
                message=payload.get("message"),
                d=d,
            )
        except Exception as e:
            logger.error(f"[{self.device.id}] Group Handler Error: {e}")
            self.u2_device = None
            raise

    def _handle_whatsapp_group_reply_batch_task(self, payload: Dict[str, Any]) -> None:
        try:
            d = self._connect_u2()
            whatsapp_service.send_messages(
                device_ip=self.processor.device_id,
                group_name=payload.get("group_name"),
                messages=payload.get("messages", []),
                d=d,
            )
        except Exception as e:
            logger.error(f"[{self.device.id}] Batch Handler Error: {e}")
            self.u2_device = None
            raise

    def _handle_messenger_reply_task(self, payload: Dict[str, Any]) -> None:
        try:
            messenger_service.send_message(
                device_ip=self.processor.device_id,
                group_name=payload.get("group_name"),
                message=payload.get("message"),
            )
        except Exception as e:
            logger.error(f"[{self.device.id}] Messenger Handler Error: {e}")
            raise

    def _handle_line_reply_task(self, payload: Dict[str, Any]) -> None:
        try:
            # Launch LINE via intent first (use line_service from core, not Frida)
            try:
                subprocess.run(
                    ["adb", "-s", self.processor.device_id, "shell", "am", "start", "-n", "jp.naver.line.android/.SplashActivity"],
                    capture_output=True, timeout=5,
                )
                time.sleep(2)
            except Exception as e:
                logger.warning(f"[{self.device.id}] LINE intent launch: {e}")
            d = self._connect_u2()
            line_service.send_message(
                device_ip=self.processor.device_id,
                group_name=payload.get("group_name"),
                message=payload.get("message"),
                d=d,
            )
        except Exception as e:
            logger.error(f"[{self.device.id}] LINE Handler Error: {e}")
            self.u2_device = None
            raise

    def stop(self) -> None:
        self.stop_event.set()
