import Java from "frida-java-bridge";
import * as WAMsgListener from "./modules/wa_message_listener";
import * as LineMsgListener from "./modules/line_message_listener";
import * as LineMsgSender from "./modules/line_message_sender";
import * as WaMsgSender from "./modules/wa_message_sender";
import * as WaBusinessMsgSender from "./modules/wa_business_message_sender";
import * as MessengerMsgSender from "./modules/messenger_message_sender";

var targetPackage = "";
var hooksInstalled = false;

function installHooks() {
	if (hooksInstalled) return;
	setTimeout(function () {
		Java.perform(function () {
			try {
				var SQLiteDatabase = Java.use("android.database.sqlite.SQLiteDatabase");

				const hookImplementation = function (table, nullColumnHack, initialValues, conflictAlgorithm) {
					try {
						var dbInstance = Java.cast(this, SQLiteDatabase);

						if (targetPackage === "jp.naver.line.android") {
							const lineResult = LineMsgListener.init(dbInstance, table, initialValues);
							if (lineResult) send(lineResult);
						} else if (targetPackage === "com.whatsapp" || targetPackage === "com.whatsapp.w4b") {
							// Debug: log ALL table inserts
							console.log("[Frida] WA DB insert - Table: " + table);
							
							// Track message_media inserts and trigger image echo directly
							if (table === "message_media") {
								console.log("[Frida] WA message_media insert detected");
								const keys = initialValues.keySet().toArray();
								let message_row_id = -1;
								let file_path = "";
								let mime_type = "";
								
								for (let i = 0; i < keys.length; i++) {
									let key = keys[i].toString();
									let val = initialValues.get(key);
									console.log("[Frida]   " + key + " = " + (val ? val.toString().substring(0, 50) : "null"));
									if (key === "message_row_id") {
										message_row_id = val ? val.toString() : "-1";
									}
									if (key === "file_path") {
										file_path = val ? val.toString() : "";
									}
									if (key === "mime_type") {
										mime_type = val ? val.toString() : "";
									}
								}
								
								// Track this media insert for fallback detection
								if (message_row_id !== -1 && file_path !== "") {
									WAMsgListener.trackMediaInsert(message_row_id, file_path);
									
									// Check if this is an image and trigger echo directly
									let isImage = false;
									if (mime_type && (mime_type.indexOf("image") !== -1 || mime_type.indexOf("photo") !== -1)) {
										isImage = true;
									} else if (file_path && (file_path.indexOf("WhatsApp Images") !== -1 || file_path.endsWith(".jpg") || file_path.endsWith(".jpeg") || file_path.endsWith(".png") || file_path.endsWith(".webp"))) {
										isImage = true;
									}
									
									if (isImage) {
										console.log("[Frida] IMAGE MEDIA DETECTED: row_id=" + message_row_id + ", path=" + file_path);
										// Trigger immediate image echo by sending payload
										send({
											type: "DIRECT_IMAGE",
											message_row_id: message_row_id,
											file_path: file_path,
											mime_type: mime_type,
											is_image: true
										});
									}
								} else {
									console.log("[Frida] message_media missing data: row_id=" + message_row_id + ", path=" + file_path);
								}
							}
							
							// Process message table inserts normally
							if (table === "message") {
								const waResult = WAMsgListener.init(dbInstance, initialValues);
								if (waResult) {
									send(waResult);
								} else {
									// Log ALL inserts for WhatsApp to identify the image table
									const keys = initialValues.keySet().toArray();
									let logMsg = "[Frida] WA insert. Table: " + table + " Keys: ";
									for (let i = 0; i < keys.length; i++) {
										let val = initialValues.get(keys[i].toString());
										// Truncate long values but keep important IDs/types
										let valStr = val ? val.toString() : "null";
										if (valStr.length > 50) valStr = valStr.substring(0, 50) + "...";
										logMsg += keys[i] + "=" + valStr + ", ";
									}
									console.log(logMsg);
								}
							}
						}
					} catch (error) {
						console.log("[Frida] Hook Error: " + error);
					}

					if (conflictAlgorithm !== undefined) {
						return this.insertWithOnConflict(table, nullColumnHack, initialValues, conflictAlgorithm);
					} else {
						return this.insert(table, nullColumnHack, initialValues);
					}
				};

				SQLiteDatabase.insertWithOnConflict.overload(
					'java.lang.String', 'java.lang.String', 'android.content.ContentValues', 'int'
				).implementation = function (table, nullColumnHack, initialValues, conflictAlgorithm) {
					return hookImplementation.call(this, table, nullColumnHack, initialValues, conflictAlgorithm);
				};

				SQLiteDatabase.insert.overload(
					'java.lang.String', 'java.lang.String', 'android.content.ContentValues'
				).implementation = function (table, nullColumnHack, initialValues) {
					return hookImplementation.call(this, table, nullColumnHack, initialValues);
				};

				hooksInstalled = true;
				console.log("[Frida] Hooks installed for " + targetPackage);
			} catch (e) {
				console.error("[Frida] Error installing hooks: " + e);
			}
		});
	}, 1000);
}

rpc.exports = {
	lineSend: function (userId, displayName, message) {
		return LineMsgSender.send(userId, displayName, message);
	},
	waSend: function (phoneNumber, message) {
		return WaMsgSender.send(phoneNumber, message);
	},
	waBusinessSend: function (phoneNumber, message) {
		return WaBusinessMsgSender.send(phoneNumber, message);
	},
	messengerSend: function (userId, message) {
		return MessengerMsgSender.send(userId, message);
	},
	setTargetPackage: function (pkg) {
		targetPackage = pkg;
		console.log("[Frida] Target package set to: " + targetPackage);
		installHooks();
	}
};
