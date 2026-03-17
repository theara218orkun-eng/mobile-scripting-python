"""
Test Processor Server - Simulates a message processor for testing.
Receives intercepted messages and returns auto-reply instructions.
"""
from http.server import HTTPServer, BaseHTTPRequestHandler
import json
from datetime import datetime

class ProcessorHandler(BaseHTTPRequestHandler):
    def do_POST(self):
        content_length = int(self.headers.get('Content-Length', 0))
        body = self.rfile.read(content_length)
        
        try:
            data = json.loads(body)
            
            # Log received message
            platform = data.get('platform', 'unknown')
            content = data.get('content', '')
            user_info = data.get('user_info', {})
            chat = data.get('chat', {})
            
            username = user_info.get('phone', '') or user_info.get('username', '')
            chat_name = chat.get('name', '') or chat.get('uuid', '')
            
            print(f"\n[{datetime.now().strftime('%H:%M:%S')}] "
                  f"[{platform.upper()}] From: {username} | Chat: {chat_name}")
            print(f"  Message: {content}")
            
            # Auto-reply logic (customize as needed)
            reply = None
            if content:
                reply = f"Auto-reply: Received your message at {datetime.now().strftime('%H:%M')}"
            
            # Send response
            response = {"message": reply} if reply else {}
            
            self.send_response(200)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps(response).encode())
            
        except Exception as e:
            self.send_response(500)
            self.send_header('Content-Type', 'application/json')
            self.end_headers()
            self.wfile.write(json.dumps({"error": str(e)}).encode())
    
    def do_GET(self):
        """Health check endpoint"""
        self.send_response(200)
        self.send_header('Content-Type', 'application/json')
        self.end_headers()
        self.wfile.write(json.dumps({"status": "ok", "time": datetime.now().isoformat()}).encode())
    
    def log_message(self, format, *args):
        """Suppress default HTTP server logs"""
        pass

def main():
    host = 'localhost'
    port = 8000
    
    print(f"╔════════════════════════════════════════════════════════╗")
    print(f"║       Test Processor Server                            ║")
    print(f"╠════════════════════════════════════════════════════════╣")
    print(f"║  URL: http://{host}:{port}/api/webhook                   ║")
    print(f"║  Status: Running...                                    ║")
    print(f"║  Press Ctrl+C to stop                                  ║")
    print(f"╚════════════════════════════════════════════════════════╝")
    print()
    
    server = HTTPServer((host, port), ProcessorHandler)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
        server.shutdown()

if __name__ == "__main__":
    main()
