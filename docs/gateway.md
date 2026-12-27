# Gateway setup

The frame connects to the gateway and the gateway connects to Immich. Python 3.9 or later is sufficient. Keep the service on a trusted LAN and restrict access to the frame or trusted devices. Plain LAN HTTP exposes bearer tokens and photo previews to anyone who can observe the traffic.

## Run locally

Create an Immich album containing the photos for the frame. Create a key with `album.read` and `asset.view`. Immich 4 also needs `asset.read` to enumerate album photos through its timeline API.

```sh
python3 gateway/configure.py
python3 gateway/server.py --bind GATEWAY_LAN_IP --port 8787
```

Enter your Immich URL and the exact album name or UUID, then paste the API key into the hidden prompt. On the frame, enter the gateway URL and the generated frame token under **Immich**. Keep the Immich key on the server. Replacing the gateway configuration generates a new frame token.

The frame caches up to 60 previews or 64 MiB after viewing them. Offline playback uses those cached files. An album that has never been loaded needs a network connection.

## Slideshow refresh, cache and offline

- A refresh that returns an empty album is reported as **"Album jest pusty."** — this is a successful, distinct outcome from a network or parse error.
- When the gateway is unreachable or the album cannot be parsed, the frame falls back to the photos available in the local cache and reports **"Odtwarzam z cache (brak połączenia z gateway)."** If there is no cache either, it reports **"Brak połączenia z gateway i pusty cache."**
- The gateway API, the management protocol and ZM-02/ZM-03 are unchanged; no field was added to the remotely signed settings. The ordering preference is local only.
- Corrupted images are reported once and skipped without looping; auto-advance moves to the next photo.

## Proxmox

The helper script installs the gateway in a dedicated Debian 12 or 13 LXC. Copy this repository to the Proxmox host and run `bash deploy/proxmox-create.sh` as root. Select the local Debian template, container storage and LAN bridge. The script creates an unprivileged 1-core container with 512 MiB RAM and 4 GiB disk.

Once the container is running, run `pct enter CTID` on the host and then `zoomme-configure` inside the container. Enter the LAN address, the Immich endpoint and album details. The systemd service listens on port 8787. Use a fixed DHCP reservation for the gateway and avoid forwarding port 8787 from the Internet.

## Home Assistant panel

Place a `home.json` file next to the gateway configuration. Use the following structure with your own HTTPS URL, Home Assistant access token and sensor entity IDs:

```json
{
  "url": "https://home-assistant.example.com",
  "token": "REPLACE_WITH_A_HOME_ASSISTANT_TOKEN",
  "rooms": [
    {
      "label": "Living room",
      "temperature": "sensor.living_room_temperature",
      "humidity": "sensor.living_room_humidity"
    }
  ]
}
```

Restrict the file to the gateway service account. In the Proxmox container use `/etc/zoomme-gateway/home.json`, owned by `root:zoomme` with mode `0640`. Restart the service after editing. The gateway renders only the configured sensor readings from Home Assistant. Its Home Assistant credential stays on the server.
