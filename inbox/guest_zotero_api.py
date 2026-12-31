"""Personal-library only, no files, groups, redirects or browser-supplied API paths."""
import json
from urllib.parse import parse_qsl, urlencode
from urllib.request import ProxyHandler, Request, build_opener

from .zotero import IdentityReview, bibliographic_data, match, normalize_doi
from .zotero_api import API_ROOT, NoRedirect, ZoteroAPI, ZoteroError


class TargetChanged(Exception):
    """The approved collection is missing, renamed or ambiguous."""


class PersonalLibrary(ZoteroAPI):
    def __init__(self, user, key):
        super().__init__("user", user, key, None)
        self.opener = build_opener(ProxyHandler({}), NoRedirect())

    def verify(self):
        status, _, body = self._request(API_ROOT + "/keys/current")
        self._check(status)
        info = self._json(body, dict)
        access = info["access"]
        user = access.get("user", {})
        if (self.library != "users/" + str(info["userID"])
                or user.get("library") is not True or user.get("write") is not True
                or user.get("notes") or access.get("groups")):
            raise ZoteroError("Personal library permission required", status=403)
        return info["username"]

    def collections(self):
        version, rows = self._list("collections")
        return version, {row["key"]: row["data"]["name"] for row in rows
                         if not row["data"].get("deleted")}

    def target(self, name, key, guard):
        version, names = self.collections()
        self.target_version = version
        if key:
            if names.get(key) != name:
                raise TargetChanged
            return key
        existing = [k for k, value in names.items() if value == name]
        if len(existing) > 1:
            raise TargetChanged
        if existing:
            return existing[0]
        guard()
        status, _, body = self._request(
            self._url("collections"), method="POST",
            headers={"Content-Type": "application/json", "If-Unmodified-Since-Version": str(version)},
            data=json.dumps([dict(name=name, parentCollection=False)]).encode())
        self._check(status)
        row = self._json(body, dict)["successful"]["0"]
        self._validate_items([row])
        if row["data"]["name"] != name:
            raise TargetChanged
        return row["key"]

    def sync_one(self, paper, key, name, guard):
        ids = {"pmid": paper["pmid"]}
        doi = normalize_doi(paper["doi"])
        if doi:
            ids["doi"] = doi
        version, rows = self.top()  # versioned, paginated and includes trash
        # A cached item list does not certify the collection at a newer
        # library version. Never combine snapshots from different versions.
        if version != self.target_version:
            self.target(name, key, guard)
            if version != self.target_version:
                raise ZoteroError("Library changed during collection verification")
        item, _ = match(rows, ids, paper["title"], None)
        if item is None:
            data = bibliographic_data(dict(paper, date=paper["year"]), ids)
            data["collections"] = [key]
            if paper["authors"]:
                data["creators"] = [dict(creatorType="author", name=name)
                                    for name in paper["authors"].split(", ") if name]
            guard()
            created = self.create(data, version)
            match([created], ids, "", created["key"])
            if key not in created["data"]["collections"]:
                raise ZoteroError("Missing collection")
            # The conditional POST committed against this exact snapshot.
            # A subsequent conditional GET can reuse it on a 304.
            if type(created.get("version")) is int and created["version"] > version:
                self.cached_top = created["version"], rows + [created]
            return "created"
        memberships = item["data"]["collections"]
        if not isinstance(memberships, list):
            raise ZoteroError("Incomplete memberships")
        if key not in memberships:
            # A single-item PATCH conditions only on the item version. Use
            # the multi-object endpoint with a library precondition as well
            # as the existing item's key/version. Never retry via PATCH.
            if type(item.get("version")) is not int or not 0 < item["version"] <= version:
                raise ZoteroError("Unverified item version")
            change = dict(key=item["key"], version=item["version"],
                          collections=memberships + [key])
            guard()
            try:
                updated = self.create(change, version)
            finally:
                # Even the last row (or a lost reply) must detect a changed
                # target and invalidate previews/retries for this revision.
                self.target(name, key, guard)
            if (updated["key"] != item["key"] or
                    set(updated["data"]["collections"]) != set(change["collections"])):
                raise ZoteroError("Unconfirmed collection membership")
        return "reused"


class OAuth:
    root = "https://www.zotero.org/oauth/"

    def __init__(self, consumer, secret):
        if not consumer or not secret:
            raise ValueError("Missing OAuth application configuration")
        self.consumer = consumer
        self.secret = secret

    def _exchange(self, path, **options):
        from oauthlib.oauth1 import Client

        client = Client(self.consumer, client_secret=self.secret, **options)
        url, headers, _ = client.sign(self.root + path, http_method="POST")
        opener = build_opener(ProxyHandler({}), NoRedirect())
        with opener.open(Request(url, headers=headers, method="POST"), timeout=12) as response:
            raw = response.read(8193)
            if response.status != 200 or len(raw) > 8192 or response.length:
                raise ValueError
        pairs = parse_qsl(raw.decode(), strict_parsing=True)
        result = dict(pairs)
        if len(pairs) != len(result) or not result.get("oauth_token") or not result.get("oauth_token_secret"):
            raise ValueError
        return result

    def begin(self, callback):
        data = self._exchange("request", callback_uri=callback)
        if data.get("oauth_callback_confirmed", "true") != "true":
            raise ValueError
        token = data["oauth_token"]
        url = self.root + "authorize?" + urlencode(dict(
            oauth_token=token, library_access=1, write_access=1, notes_access=0,
            all_groups="none"))
        return url, token, data["oauth_token_secret"]

    def finish(self, token, secret, verifier):
        data = self._exchange("access", resource_owner_key=token,
                              resource_owner_secret=secret, verifier=verifier)
        return data["userID"], data["oauth_token_secret"]
