# Artwork Curator on Unraid

`artwork-curator.xml` in this folder is the Unraid template for Artwork Curator, and `ca_profile.xml` at the repository root is its Community Applications profile. Once the app is listed, install it from the **Apps** tab. Until then, add the template by hand.

## Install the template by hand

1. Copy `artwork-curator.xml` to your flash drive at `/boot/config/plugins/dockerMan/templates-user/`.
2. Open the **Docker** tab and click **Add Container**.
3. Pick **artwork-curator** from the template list.
4. Check the port and the three appdata paths, then click **Apply**.
5. Open the web UI at `http://<unraid-ip>:4567` and set your Plex address and token under Settings.

## The paths

The config, bulk import and log paths are required, and default to folders under `/mnt/user/appdata/artwork-curator/`. The rest are optional, and Unraid skips any you leave empty.

- **Media** is for Save as Plex local media assets. Give it the container path your Plex container uses for the same folder, and you need no path mappings. Add one path for each library root that sits elsewhere. [Plex local media assets](../README.md#plex-local-media-assets) has the detail.
- **Kometa assets** is your Kometa asset folder, and **Kometa config** is the folder that holds Kometa's `config.yml`. [Kometa asset directory](../README.md#kometa-asset-directory) has the detail.
- **Docker socket** and **DOCKER_HOST** sit under **Show more settings**. Running Kometa on new or updated assets needs one of the two. Set the socket to `/var/run/docker.sock`, or point `DOCKER_HOST` at a socket proxy.

The template sets no time zone, because Unraid passes its own time zone to every container. The scheduler runs on that time.

## Coming from Artwork Uploader

Artwork Uploader for Plex became Artwork Curator in v1.7.2, and its container paths moved from `/artwork-uploader/` to `/artwork-curator/`. To keep an existing install, point the config, bulk import and log paths in this template at your old appdata folders.
