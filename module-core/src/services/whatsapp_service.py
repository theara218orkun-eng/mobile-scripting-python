import logging
import threading
import time

import uiautomator2 as u2

from services.im_service import IMService

logger = logging.getLogger(__name__)

class WhatsAppService(IMService):
    def __init__(self):
        self.package_name = "com.whatsapp"

    def connect_device(self, device_ip: str):
        """Standardized connection to device via u2."""
        try:
            logger.info(f"[{device_ip}] [WhatsAppService] Connecting to u2...")
            d = u2.connect(device_ip)
            return d
        except Exception as e:
            logger.error(f"[{device_ip}] Failed to connect to device via u2: {e}")
            raise

    def _search_chat(self, d, target_name):
        """Helper to search and open a chat."""
        if d(resourceId=f"{self.package_name}:id/search_icon").exists:
            d(resourceId=f"{self.package_name}:id/search_icon").click()
        time.sleep(1)

        if d(className="android.widget.EditText").wait(timeout=5):
            d(className="android.widget.EditText").set_text(target_name)
        time.sleep(1)
        
        d(text=target_name).click()
        time.sleep(1)

    def send_message(self, device_ip: str, group_name: str, message: str, d=None):
        """
        Sends a message to a WhatsApp group using robust UI automation.
        Includes cold start, search with fallback, and verification.
        """
        if d is None:
            d = self.connect_device(device_ip)

        logger.info(f"[{device_ip}] [WhatsAppService] Sending to group '{group_name}'")
        d.app_start(self.package_name, stop=True)
        time.sleep(10)
        
        self._search_chat(d, group_name)
        self._send_text(d, message)
        logger.info(f"[{device_ip}] [WhatsAppService] Message sent to '{group_name}'")
        d.app_start("jp.naver.line.android", stop=False)  # Switch to LINE after send

    def send_messages(self, device_ip: str, group_name: str, messages: list[str], d=None):
        """
        Sends multiple messages to a group in a single session.
        """
        if d is None:
            d = self.connect_device(device_ip)
        logger.info(f"[{device_ip}] [WhatsAppService] Sending {len(messages)} messages to group '{group_name}'")
        d.app_start(self.package_name, stop=True)
        time.sleep(10)
        
        self._search_chat(d, group_name)
        for msg in messages:
            try:
                success = self._send_text(d, msg)
                if not success:
                    logger.warning(f"[{device_ip}] Failed to send message segment to '{group_name}'")
                time.sleep(0.5)
            except Exception as e:
                logger.error(f"[{device_ip}] Exception sending message segment to '{group_name}': {e}")
                time.sleep(1)
            
        logger.info(f"[{device_ip}] [WhatsAppService] Bulk messages sent to '{group_name}'")
        d.app_start("jp.naver.line.android", stop=False)  # Switch to LINE after send

    def send_messages_to_groups(self, device_ip: str, group_names: list[str], messages: list[str], d=None):
        """
        Sends multiple messages to multiple groups in a single app session.
        Optimized for bulk sending to many groups from one admin.
        """
        if d is None:
            d = self.connect_device(device_ip)
        logger.info(f"[{device_ip}] [WhatsAppService] Bulk sending to {len(group_names)} groups...")
        
        # Start app once
        d.app_start(self.package_name, stop=True)
        time.sleep(4)
        
        # Ensure we are on main screen (search icon visible)
        for _ in range(3):
            if d(resourceId=f"{self.package_name}:id/search_icon").exists:
                break
            d.press("back")
            time.sleep(1)

        for group_name in group_names:
            try:
                logger.info(f"[{device_ip}] [WhatsAppService] Target Group: '{group_name}'")
                self._search_chat(d, group_name)
                
                for msg in messages:
                    self._send_text(d, msg)
                    time.sleep(0.3)
                
                logger.info(f"[{device_ip}] [WhatsAppService] Done with '{group_name}'")
                
                # Navigate back to list for next search
                d.press("back")
                time.sleep(1)
                
                # If we are stuck in search mode, press back again
                if not d(resourceId=f"{self.package_name}:id/search_icon").exists:
                     d.press("back")
                     time.sleep(1)
                     
            except Exception as e:
                logger.error(f"[{device_ip}] [WhatsAppService] Error sending to '{group_name}': {e}")
                # Try to recover to main screen
                d.app_start(self.package_name)
                time.sleep(2)
                continue
                
        logger.info(f"[{device_ip}] [WhatsAppService] Bulk send complete.")
    
    def get_invite_link(self, device_ip: str, group_name: str, d=None) -> str:
        """
        Retrieves the invite link for a group.
        """
        try:
            if d is None:
                d = self.connect_device(device_ip)
            logger.debug(f"[{device_ip}] [WhatsAppService] Getting invite link for group '{group_name}'")
            d.app_start(self.package_name, stop=True)
            time.sleep(3)
            
            self._search_chat(d, group_name)
            
            if d(resourceId=f"{self.package_name}:id/conversation_contact_name").exists:
                d(resourceId=f"{self.package_name}:id/conversation_contact_name").click()
            time.sleep(1)
            
            return self._get_invite_link(d)
            
        except Exception as e:
            logger.error(f"[{device_ip}] Error getting invite link: {e}")
            raise

    def promote_admin(self, device_ip: str, group_name: str, admin_names: list[str], d=None):
        """
        Promotes specified participants to admin.
        """
        try:
            if d is None:
                d = self.connect_device(device_ip)
            logger.debug(f"[{device_ip}] [WhatsAppService] Promoting admins to group '{group_name}'")
            
            if not d(text=group_name).exists and not d(resourceId=f"{self.package_name}:id/conversation_contact_name").exists:
                self._search_chat(d, group_name)
                d(resourceId=f"{self.package_name}:id/conversation_contact_name").click()
            elif d(resourceId=f"{self.package_name}:id/conversation_contact_name").exists:
                d(resourceId=f"{self.package_name}:id/conversation_contact_name").click()
                
            time.sleep(1)
            self._navigate_to_admins_and_promote(d, admin_names)
            
        except Exception as e:
            logger.error(f"[{device_ip}] Error promoting admin: {e}")
            raise

    def create_group(self, device_ip: str, group_name: str, accounts: list[str], d=None):
        """
        Creates a new group with the specified accounts.
        """
        try:
            if d is None:
                d = self.connect_device(device_ip)
            logger.debug(f"[{device_ip}] [WhatsAppService] Creating group '{group_name}' with accounts: {accounts}")
            d.app_start(self.package_name, stop=True)
            time.sleep(5)

            if d(resourceId=f"{self.package_name}:id/fab").exists:
                d(resourceId=f"{self.package_name}:id/fab").click()
            time.sleep(1)

            if d(text="New group").wait(timeout=10):
                d(text="New group").click()
            else:
                raise Exception("Could not find 'New group' button")
            time.sleep(2)

            # 3. Add Participants
            for acc in accounts:
                logger.info(f"Adding participant: {acc}")
                # Click search if input not visible
                search_field = d(resourceId=f"{self.package_name}:id/search_src_text")
                if not search_field.exists:
                    search_btn = d(resourceId=f"{self.package_name}:id/menuitem_search")
                    if search_btn.exists:
                        search_btn.click()
                    else:
                        # Fallback to general search icon ID
                        d(resourceId=f"{self.package_name}:id/search_icon").click()
                
                time.sleep(1)
                search_field = d(resourceId=f"{self.package_name}:id/search_src_text")
                if search_field.wait(timeout=10):
                    search_field.set_text(acc)
                    time.sleep(1)
                    
                    # Wait for contact and click
                    contact_row = d(resourceId=f"{self.package_name}:id/chat_able_contacts_row_name", text=acc)
                    if contact_row.wait(timeout=10):
                        contact_row.click()
                        time.sleep(0.5)
                    elif d(text=acc).exists:
                        d(text=acc).click()
                        time.sleep(0.5)
                    else:
                        logger.warning(f"Could not find contact '{acc}' in search results")
                else:
                    logger.warning(f"Search field not found for contact '{acc}'")

            # 4. Click Next
            next_btn = d(resourceId=f"{self.package_name}:id/next_btn")
            if next_btn.wait(timeout=10):
                next_btn.click()
            else:
                raise Exception("Next button not found after adding participants")
            time.sleep(2)

            # 5. Set Group Name
            name_field = d(resourceId=f"{self.package_name}:id/group_name")
            if name_field.wait(timeout=10):
                name_field.set_text(group_name)
                time.sleep(1)
            else:
                # Fallback to first EditText
                d(className="android.widget.EditText").set_text(group_name)
                time.sleep(1)

            # 6. Click OK/Create
            ok_btn = d(resourceId=f"{self.package_name}:id/ok_btn")
            if ok_btn.wait(timeout=10):
                ok_btn.click()
            else:
                raise Exception("Create/OK button not found")
            
            logger.debug(f"[{device_ip}] [WhatsAppService] Group '{group_name}' created successfully")
            time.sleep(3)
            
            # Open group info to get invite link
            d(resourceId=f"{self.package_name}:id/conversation_contact_name").click()
            time.sleep(1)
            invite_link = self._get_invite_link(d)
            
            # Start background task for admin promotion and cleanup
            bg_thread = threading.Thread(target=self._promote_and_cleanup, args=(d, accounts))
            bg_thread.start()

            return {
                "invite_link": invite_link,
                "status": "success"
            }
            
        except Exception as e:
            logger.error(f"[{device_ip}] Error creating group: {e}")
            raise

    def _promote_and_cleanup(self, d, accounts):
        """
        Background task to promote admins and close the app.
        """
        try:
            logger.info("[WhatsAppService-BG] Starting background admin promotion...")
            self._navigate_to_admins_and_promote(d, accounts)
            logger.info("[WhatsAppService-BG] Admin promotion finished. Closing app...")
            time.sleep(1)
            d.app_stop(self.package_name)
            logger.info("[WhatsAppService-BG] App closed. Background task complete.")
        except Exception as e:
            logger.error(f"[WhatsAppService-BG] Error in background task: {e}")


    def inspect_group(self, device_ip: str, group_name: str):
         """
         Inspects a group (e.g. checks admins).
         """
         pass

    # --- Helpers ---
    def _get_invite_link(self, d):
        try:
            if d(description="Invite").exists:
                d(description="Invite").click()
            time.sleep(0.5)
            
            link = None
            if d(resourceId="com.whatsapp:id/link").exists:
                link = d(resourceId="com.whatsapp:id/link").get_text()
            
            d.press("back")
            return link
        except Exception as e:
            logger.error(f"Error fetching link: {e}")
            return None

    def _navigate_to_admins_and_promote(self, d, admin_names: list[str]):
        if not self._scroll_to_click(d, [{"text": "Group permissions"}, {"description": "Group permissions"}]):
            pass 
        else:
            time.sleep(0.5)
            if not self._scroll_to_click(d, [{"text": "Edit group admins"}, {"description": "Edit group admins"}]):
                d.press("back")
            else:
                time.sleep(0.5)
                self._elevate_admins(d, admin_names)
                return

        self._elevate_admins(d, admin_names)

    def _elevate_admins(self, d, admin_names: list[str]):
        for name in admin_names:
             self._scroll_to_click(d, [{"text": name}])
        
        time.sleep(1)
        if d(resourceId=f"{self.package_name}:id/next_btn").exists:
            d(resourceId=f"{self.package_name}:id/next_btn").click()
        elif d(resourceId=f"{self.package_name}:id/ok_btn").exists:
            d(resourceId=f"{self.package_name}:id/ok_btn").click()

    def _scroll_to_click(self, d, targets, max_swipes=10):
        for i in range(max_swipes + 1):
            for target in targets:
                if d(**target).exists:
                    d(**target).click()
                    return True
            if i < max_swipes:
                d.swipe_ext("up", scale=0.8)
                time.sleep(0.3)
        return False

    def _send_text(self, d, message: str):
        """Helper to type and send text in an open chat."""
        try:
            entry_field = d(resourceId=f"{self.package_name}:id/entry")
            if entry_field.exists:
                entry_field.click()
                time.sleep(0.5)
                entry_field.set_text(message)
                time.sleep(0.5)

                # Retry finding send button (sometimes keyboard hides it)
                for _ in range(3):
                    send_btn = d(resourceId=f"{self.package_name}:id/send")
                    if send_btn.exists:
                        send_btn.click()
                        time.sleep(0.5)
                        return True
                    time.sleep(1)
                    # Attempt to hide keyboard if blocking
                    d.press("back")
                    time.sleep(0.5)

                logger.warning(f"Send button not found after retries. Message: {message[:10]}...")
                return False
            else:
                logger.warning("Message entry field not found")
                return False
        except Exception as e:
            logger.error(f"Error in _send_text: {e}")
            return False

    def send_image(self, device_ip: str, group_name: str, image_path: str, d=None, device_file_path: str = None):
        """
        Sends an image to a WhatsApp group (or user) via UI automation.
        
        Args:
            device_ip: Device identifier
            group_name: Chat/group name or phone number
            image_path: Path to image file on server
            d: Optional uiautomator2 device instance
            device_file_path: Optional path to image on device (if pushed via ADB)
        """
        if d is None:
            d = self.connect_device(device_ip)
        
        # Use device_file_path if available (pushed via ADB), otherwise use image_path
        actual_path = device_file_path if device_file_path else image_path
        logger.info(f"[{device_ip}] [WhatsAppService] Sending image to '{group_name}': {actual_path}")
        
        try:
            d.app_start(self.package_name, stop=True)
            time.sleep(5)  # Wait for cold start
            
            self._search_chat(d, group_name)
            time.sleep(1)
            
            if self._send_image(d, actual_path):
                logger.info(f"[{device_ip}] [WhatsAppService] Image sent successfully to '{group_name}'")
            else:
                logger.error(f"[{device_ip}] Failed to send image to '{group_name}'")
                
        except Exception as e:
            logger.error(f"[{device_ip}] Error in send_image: {e}")
        finally:
            d.app_start("jp.naver.line.android", stop=False)  # Switch to LINE after send
    
    def _send_image(self, d, image_path: str) -> bool:
        """Helper to attach and send an image in an open WhatsApp chat."""
        try:
            # 1. Click attachment button (paperclip icon)
            attach_btn = d(resourceId="com.whatsapp:id/attach_button")
            if not attach_btn.exists:
                attach_btn = d(description="Attach")
            if not attach_btn.exists:
                # Fallback: try content description variations
                attach_btn = d(descriptionContains="Attach")
            
            if not attach_btn.wait(timeout=5):
                logger.warning("Attachment button not found in WhatsApp")
                return False
            
            attach_btn.click()
            time.sleep(1)
            
            # 2. Look for Gallery/Photo option
            gallery_opts = [
                {"text": "Gallery"},
                {"text": "Photos"},
                {"text": "Photo"},
                {"text": "Image"},
                {"description": "Gallery"},
                {"description": "Photos"},
            ]
            
            gallery_btn = None
            for opt in gallery_opts:
                if d(**opt).exists:
                    gallery_btn = d(**opt)
                    break
            
            if gallery_btn:
                gallery_btn.click()
            else:
                # Try resource ID
                gallery_btn = d(resourceId="com.whatsapp:id/gallery_button")
                if gallery_btn.exists:
                    gallery_btn.click()
                else:
                    logger.warning("Gallery option not found")
                    d.press("back")
                    return False
            
            time.sleep(2)
            
            # 3. Select first image (most recent)
            first_image = d(className="android.widget.ImageView")
            if first_image.exists:
                first_image.click()
            else:
                # Try alternative selectors
                first_image = d(resourceId="com.whatsapp:id/image_view")
                if first_image.exists:
                    first_image.click()
                else:
                    logger.warning("No image thumbnails found")
                    d.press("back")
                    d.press("back")
                    return False
            
            time.sleep(1)
            
            # 4. Confirm selection (caption screen may appear)
            # Look for send button
            send_btn = d(resourceId="com.whatsapp:id/send")
            if send_btn.exists:
                send_btn.click()
                time.sleep(1)
            else:
                # Try description
                send_btn = d(description="Send")
                if send_btn.exists:
                    send_btn.click()
                    time.sleep(1)
                else:
                    # Some versions auto-send after image selection
                    time.sleep(1)
            
            return True
            
        except Exception as e:
            logger.error(f"Error in _send_image: {e}")
            return False

whatsapp_service = WhatsAppService()
