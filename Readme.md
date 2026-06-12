# Haven

**Haven** is a browser-based local network collaboration platform that enables users on the same Wi-Fi/LAN to communicate, share files, and collaborate in private or group spaces without relying on external services or cloud infrastructure.

Built using Python's standard library HTTP server, Haven provides messaging, file sharing, voice notes, user profiles, friend management, and group collaboration through a simple web interface.

---

## Features

### User Accounts
- User registration and login
- Persistent user accounts
- Custom display names
- Profile status/about section
- Profile photo upload

### Friends & Presence
- Add friends by username
- Friends list management
- Online/offline status indicators
- Direct private conversations

### Messaging
- Text messaging
- Private one-to-one chats
- Group conversations
- Message sender identification using display names
- Latest message previews in chat list
- Unread message indicators

### Groups & Collaboration
- Create group chats
- Add members during creation
- Add members later from group settings
- Group profile photo support
- Group member management
- Group renaming
- Group deletion by owner
- Private member-only rooms

### File Sharing
- Upload files to chats
- Multiple file uploads
- Download shared files
- Persistent file storage
- Audio file playback support

### Voice Notes
- Record voice messages directly from the browser
- Upload audio recordings when browser recording is unavailable
- Play voice notes within chats

### User Experience
- Browser-based interface
- No frontend build tools required
- Profile sidebar
- Chat details sidebar
- Invite link copy support
- Automatic room, friend, and message refresh

### Local Network Access
- Works across devices connected to the same Wi-Fi network
- Local network access link displayed by the server
- Helper client script for discovering shareable links

---

## Technology Stack

### Backend
- Python
- ThreadingHTTPServer
- BaseHTTPRequestHandler

### Frontend
- HTML
- CSS
- JavaScript

### Communication
- HTTP Request/Response Architecture
- Browser Fetch API
- Polling using `setInterval()`

### Storage
- JSON-based persistent storage
- Local file system storage

---

## Architecture

Haven uses a custom HTTP server built entirely with Python's standard library.

The browser communicates with the server through REST-style endpoints such as:

```http
/api/auth
/api/friends
/api/rooms
/api/rooms/<room>/messages
```

### Framework-Free Design

Haven does **not** use:

- Flask
- FastAPI
- Django
- WebSockets
- External databases

Instead, it relies on:

- Threaded HTTP request handling
- JSON-based persistence
- Local file storage
- Periodic client polling

---

## Project Structure

```text
server/
│
├── accounts/
├── rooms/
│   ├── room-1/
│   ├── room-2/
│   └── ...
│
├── uploads/
├── metadata/
└── server.py
```

Uploaded files are stored inside their respective room directories.

---

## How It Works

1. Users register and create accounts.
2. Friends can be added using usernames.
3. Users create private or group rooms.
4. Messages and files are exchanged through HTTP requests.
5. Clients periodically poll the server for updates.
6. Files and metadata are stored locally on the host machine.

---

## Key Highlights

- LAN-based communication platform
- Multi-user collaboration environment
- Browser-accessible interface
- Persistent account management
- Group communication and file sharing
- Voice note support
- Framework-free backend implementation
- Built entirely using Python standard library networking components

---

## Future Enhancements

- WebSocket-based real-time communication
- End-to-end encryption
- Database integration
- Message search functionality
- Push notifications
- Mobile-friendly interface

---

## Author

**Gaurangi**  
B.Tech Computer Science Engineering  
Jaypee University

---

**Haven — Your shared space on the local network.**