import re

import apprise
from typing import Optional

def redact_channel_url(url: str) -> str:
    """Name a notification channel by its URL's scheme. Everything after it can hold a credential."""
    # Without "://" at the front, the first characters may be the credential itself
    # A config.json edited by hand can hold a channel that is not a string
    scheme = re.match(r"[a-z0-9]+://", str(url), re.IGNORECASE)
    return f"{scheme.group() if scheme else ''}***"

class NotifyService:

    def __init__(self):
        asset = apprise.AppriseAsset(http_redirects=False)
        self.apobj = apprise.Apprise(asset=asset)

    def add_url(self, url: str):
        self.apobj.add(url)

    def clear_urls(self):
        self.apobj.clear()

    def send_notification(self, title, message) -> Optional[bool]:
        return self.apobj.notify(
            body=message,
            title=title
        )

