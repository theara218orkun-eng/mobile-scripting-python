import Java from "frida-java-bridge";

const senderCache = new Map();
const mediaCache = new Map(); // Cache for media messages: message_row_id -> media_info
const lastMediaInsert = { time: 0, message_row_id: -1, file_path: "" }; // Track last media insert

function resolveJidInfo(db, jidRowId, jidType = "person") {
	let info = { uuid: "", username: "", phone: "", type: jidType };
	if (!jidRowId) return info;

	let rowStr = jidRowId.toString();
	let cacheKey = jidType + "_" + rowStr;
	if (senderCache.has(cacheKey)) return senderCache.get(cacheKey);

	let phoneNumber = "";

	try {
		let resolvedJidRowId = jidRowId;
		if (jidType === "chat") {
			let cursor = db.rawQuery("SELECT jid_row_id FROM chat WHERE _id = ?", Java.array('java.lang.String', [rowStr]));
			if (cursor && cursor.moveToFirst()) {
				resolvedJidRowId = cursor.getLong(0);
			}
			if (cursor) cursor.close();
		}

		let query = "SELECT raw_string FROM jid WHERE _id = ?";
		let cursor = db.rawQuery(query, Java.array('java.lang.String', [resolvedJidRowId.toString()]));

		let rawJid = "";
		if (cursor && cursor.moveToFirst()) {
			rawJid = cursor.getString(0);
		}
		if (cursor) cursor.close();

		if (rawJid) {
			info.uuid = rawJid;
			phoneNumber = rawJid;
			console.log("[WA Listener] Resolved rawJid: " + rawJid);

			if (rawJid.endsWith("@g.us")) {
				info.type = "group";
			}

			if (rawJid.endsWith("@lid")) {
				console.log("[WA Listener] Attempting to map LID: " + rawJid + " (Row ID: " + resolvedJidRowId + ")");
				cursor = db.rawQuery("SELECT jid_row_id FROM jid_map WHERE lid_row_id = ?", Java.array('java.lang.String', [resolvedJidRowId.toString()]));

				let realJidRowId = -1;
				if (cursor && cursor.moveToFirst()) {
					realJidRowId = cursor.getLong(0);
				}
				if (cursor) cursor.close();

				if (realJidRowId !== -1) {
					cursor = db.rawQuery("SELECT raw_string FROM jid WHERE _id = ?", Java.array('java.lang.String', [realJidRowId.toString()]));
					if (cursor && cursor.moveToFirst()) {
						let realJid = cursor.getString(0);
						if (realJid) {
							phoneNumber = realJid;
						}
					}
					if (cursor) cursor.close();
				}
			}
		}

		if (phoneNumber && phoneNumber !== "") {
			let justNumber = phoneNumber;
			if (phoneNumber.indexOf("@s.whatsapp.net") !== -1) {
				justNumber = phoneNumber.split("@")[0];
			}
			info.phone = justNumber;
		}

		try {
			let currentPath = db.getPath();
			if (currentPath.endsWith("msgstore.db")) {
				let waPath = currentPath.replace("msgstore.db", "wa.db");
				let SQLiteDatabase = Java.use("android.database.sqlite.SQLiteDatabase");
				let waDb = SQLiteDatabase.openDatabase(waPath, null, 1);

				if (waDb) {
					let params = [info.uuid];
					let contactCursor = waDb.rawQuery("SELECT wa_name, display_name FROM wa_contacts WHERE jid = ?", Java.array('java.lang.String', params));

					if (contactCursor && contactCursor.moveToFirst()) {
						let waName = contactCursor.getString(0);
						let displayName = contactCursor.getString(1);
						info.username = waName || displayName || "";
					}
					if (contactCursor) contactCursor.close();
					waDb.close();
				}
			}
		} catch (dbErr) { }

	} catch (e) {
		console.error("[resolveJidInfo] Error: " + e);
	}

	senderCache.set(cacheKey, info);
	return info;
}

// Helper to get latest media from message_media table
function getMediaInfo(db, messageRowId) {
	try {
		console.log("[WA Media] Querying message_media for row_id: " + messageRowId);
		
		// Query message_media table - columns may vary by WhatsApp version
		// Common columns: message_row_id, file_path, filepath, mime_type, media_type, file_size, width, height
		// Note: Use mime_type (not media_type) based on actual schema
		let cursor = db.rawQuery(
			"SELECT file_path, mime_type, file_size FROM message_media WHERE message_row_id = ? ORDER BY _id DESC LIMIT 1",
			Java.array('java.lang.String', [messageRowId.toString()])
		);
		
		if (!cursor) {
			console.error("[WA Media] Cursor is null!");
			return null;
		}
		
		if (cursor.moveToFirst()) {
			let filePath = cursor.getString(0) || "";
			let mimeType = cursor.getString(1) || "";
			let fileSize = cursor.getLong(2) || 0;
			
			cursor.close();
			
			console.log("[WA Media] FOUND: path=" + filePath.substring(0, 50) + ", mime=" + mimeType + ", size=" + fileSize);
			
			// Check if it's an image
			let isImage = false;
			if (mimeType) {
				isImage = mimeType.indexOf("image") !== -1 || mimeType.indexOf("photo") !== -1;
			} else if (filePath) {
				isImage = filePath.indexOf("WhatsApp Images") !== -1 || 
				          filePath.endsWith(".jpg") || filePath.endsWith(".jpeg") || 
				          filePath.endsWith(".png") || filePath.endsWith(".webp");
			}
			
			console.log("[WA Media] isImage=" + isImage);
			
			return {
				file_path: filePath,
				mime_type: mimeType,
				file_size: fileSize,
				is_image: isImage
			};
		}
		
		if (cursor) cursor.close();
		console.log("[WA Media] No media found for row_id: " + messageRowId);
	} catch (e) {
		console.error("[getMediaInfo] Error: " + e + " stack: " + e.stack);
	}
	return null;
}

// Helper to check last media insert (fallback when message_row_id is not available)
function checkLastMediaInsert() {
	if (lastMediaInsert.time > 0 && (Date.now() - lastMediaInsert.time) < 5000) {
		console.log("[WA Media] Using cached media insert: " + lastMediaInsert.file_path);
		return {
			file_path: lastMediaInsert.file_path,
			mime_type: "image/jpeg",
			file_size: 0,
			is_image: true
		};
	}
	return null;
}

export function init(db, initialValues) {
	const Base64 = Java.use("android.util.Base64");
	try {
		let messageType = initialValues.getAsInteger("message_type");
		let content = initialValues.getAsString("text_data");
		let fromMe = initialValues.getAsInteger("from_me");
		let messageRowId = initialValues.getAsLong("message_row_id");

		// Debug: log ALL messages to see what we're getting
		console.log("[WA Listener] === New Message ===");
		console.log("[WA Listener] initialValues keys: " + Object.keys(initialValues).join(", "));
		console.log("[WA Listener] message_type: " + (messageType ? messageType.intValue() : "null"));
		console.log("[WA Listener] text_data: " + (content ? content.toString().substring(0, 50) : "null"));
		console.log("[WA Listener] from_me: " + (fromMe ? fromMe.intValue() : "null"));
		console.log("[WA Listener] message_row_id raw: " + initialValues.getAsLong("message_row_id"));
		console.log("[WA Listener] message_row_id value: " + (messageRowId ? messageRowId.longValue() : "NULL"));
		console.log("[WA Listener] messageRowId valid: " + (messageRowId && messageRowId.longValue() !== -1 && messageRowId.longValue() !== 0));

		// Check for media attachment
		let mediaInfo = null;
		if (messageRowId && messageRowId.longValue() !== -1 && messageRowId.longValue() !== 0) {
			mediaInfo = getMediaInfo(db, messageRowId.longValue());
		}
		
		// Fallback: check if media was inserted recently (within 5 seconds)
		if (!mediaInfo) {
			mediaInfo = checkLastMediaInsert();
			if (mediaInfo) {
				console.log("[WA Listener] Using fallback media detection");
			}
		}

		// Determine if this is an image message
		// message_type: 0 = text, 1 = image, 2 = video, 3 = audio, 5 = document/location
		let isImage = false;
		let hasAttachment = false;
		let mediaFilePath = null;
		
		if (mediaInfo) {
			hasAttachment = true;
			isImage = mediaInfo.is_image;
			mediaFilePath = mediaInfo.file_path;
			console.log("[WA Listener] Media detected: isImage=" + isImage + ", hasAttachment=" + hasAttachment);
		} else if (messageType !== null) {
			isImage = [1, 2].indexOf(messageType.intValue()) !== -1; // 1 = image, 2 = video (treat as image for echo)
			hasAttachment = [1, 2, 3, 5].indexOf(messageType.intValue()) !== -1;
			console.log("[WA Listener] Fallback: Detected by message_type=" + messageType.intValue() + ", isImage=" + isImage);
		}

		console.log("[WA Listener] Final: isImage=" + isImage + ", hasAttachment=" + hasAttachment + ", mediaFilePath=" + (mediaFilePath ? "yes" : "no"));

		// Process if: has text content OR is image/media type
		if ((content && (messageType === null || messageType.intValue() === 0)) || hasAttachment) {
			let timestamp = initialValues.getAsLong("timestamp");
			let chatRowId = initialValues.getAsLong("chat_row_id");
			let senderJidRowId = initialValues.getAsLong("sender_jid_row_id");

			let type = (fromMe && fromMe.intValue() === 1) ? "OUTGOING" : "INCOMING";
			let dateStr = new Date(timestamp ? timestamp.longValue() : Date.now()).toLocaleString();

			console.log("[WA Listener] Processing message: type=" + type + ", isImage=" + isImage);

			let chatInfo = resolveJidInfo(db, chatRowId, "chat");

			let senderInfo = chatInfo;
			if (senderJidRowId && senderJidRowId.longValue() !== -1 && senderJidRowId.longValue() !== 0) {
				console.log("[WA Listener] Resolving Sender JID Row: " + senderJidRowId.toString());
				let explicitSender = resolveJidInfo(db, senderJidRowId, "person");
				if (explicitSender && explicitSender.uuid) {
					senderInfo = explicitSender;
				} else {
					console.log("[WA Listener] Failed to resolve sender info for row " + senderJidRowId + ", falling back to chat info.");
				}
			} else {
				console.log("[WA Listener] No valid sender_jid_row_id (" + senderJidRowId + "), using chat info.");
			}

			// Prepare payload
			let payload = {
				type: type,
				is_group: chatInfo.type === "group",
				message_type: isImage ? "image" : "text",
				has_attachment: hasAttachment,
				chat: {
					uuid: chatInfo.uuid,
					name: chatInfo.username,
					type: chatInfo.type
				},
				user_info: {
					uuid: senderInfo.uuid,
					username: senderInfo.username,
					phone: senderInfo.phone
				},
				time: dateStr,
			};

			// Add media file path for image messages (for auto-download)
			if (isImage || hasAttachment) {
				if (mediaFilePath && mediaFilePath.length > 0) {
					payload.media_url = mediaFilePath;  // Use media_url field for consistency with main.py
					payload.media_file_path = mediaFilePath;
					console.log("[WA Listener] IMAGE DETECTED: file_path=" + mediaFilePath);
				} else {
					// No file path, mark as image but no download possible
					payload.media_url = null;
					console.log("[WA Listener] IMAGE DETECTED: but no media file path available");
				}
				payload.message_type = "image";
				payload.has_attachment = true;
			}

			// Handle text content
			if (content) {
				let javaString = Java.use("java.lang.String").$new(content.toString());
				let encodedContent = Base64.encodeToString(javaString.getBytes("UTF-8"), 2);
				payload.content = encodedContent;
			} else if (isImage) {
				// Image without caption - set placeholder
				let placeholder = "[Image]";
				let javaString = Java.use("java.lang.String").$new(placeholder);
				let encodedContent = Base64.encodeToString(javaString.getBytes("UTF-8"), 2);
				payload.content = encodedContent;
				console.log("[WA Listener] IMAGE DETECTED: message_type=" + (messageType ? messageType.intValue() : "media") + ", has_attachment=true");
			}

			return payload;
		} else {
			console.log("[WA Listener] Skipping message: no content and not an image");
		}
	} catch (e) {
		console.error("[wa_message_listener] Error: " + e + " stack: " + e.stack);
	}
	return null;
}

// Export function to track media inserts (called from agent.js hook)
export function trackMediaInsert(message_row_id, file_path) {
	lastMediaInsert.time = Date.now();
	lastMediaInsert.message_row_id = message_row_id;
	lastMediaInsert.file_path = file_path;
	console.log("[WA Media] Tracked media insert: row_id=" + message_row_id + ", path=" + file_path);
}
