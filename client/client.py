import json
import socket
import urllib.error
import urllib.request


SERVER_PORT = 5001

def local_ip():
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


def check_server(url):
    try:
        with urllib.request.urlopen(f"{url}/health", timeout=2) as response:
            return json.loads(response.read().decode("utf-8")).get("ok") is True
    except (OSError, urllib.error.URLError, json.JSONDecodeError):
        return False


def main():
    ip = local_ip()
    local_url = f"http://127.0.0.1:{SERVER_PORT}"
    wifi_url = f"http://{ip}:{SERVER_PORT}"

    print("Haven")
    print("=" * 40)
    print("Start the website server with:")
    print("  python server/server.py")
    print()

    if check_server(local_url):
        print("[ONLINE] Server is running.")
    else:
        print("[OFFLINE] Server is not running yet.")

    print()
    print(f"Open on this computer: {local_url}")
    print(f"Share on same Wi-Fi:  {wifi_url}")
    print()
    print("Example room link:")
    print(f"  {wifi_url}/room/home")
    print()
    print("Open the link, register or log in, then search users and create or join rooms.")


if __name__ == "__main__":
    main()
