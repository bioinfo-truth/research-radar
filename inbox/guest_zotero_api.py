"""Personal-library only, no files, groups, redirects or browser-supplied API paths."""
import json
from urllib.parse import parse_qsl, urlencode
from urllib.request import ProxyHandler, Request, build_opener

from .zotero import IdentityReview, bibliographic_data, match, normalize_doi
from .zotero_api import API_ROOT, NoRedirect, ZoteroAPI, ZoteroError


class TargetChanged(Exception):
    """The approved collection is missing, renamed or cannot be confirmed."""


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
            try:
                created = self.create(data, version)
            except ZoteroError as error:
                # A failed create may be the last row. Do not depend on the
                # next iteration to discover a renamed or missing collection.
                if error.status == 412:
                    self._recheck_target(name, key, guard, conflict=True)
                raise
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
        if key in memberships:
            return "reused"
        data = item["data"]
        if (type(item.get("version")) is not int or not 0 < item["version"] <= version
                or data.get("key", item["key"]) != item["key"]
                or data.get("version", item["version"]) != item["version"]
                or not data.get("itemType")):
            raise ZoteroError("Unverified item snapshot")

        # v3 multi-object writes have alternative preconditions. Only the
        # library snapshot covers the collection AND the item. Send the full
        # data object (no PATCH semantics), omitting the object precondition.
        change = dict(data, key=item["key"], collections=data["collections"] + [key])
        change.pop("version", None)
        payload = json.dumps([change]).encode()
        guard()
        conflict = False
        try:
            self._update_membership(change, payload, version)
        except ZoteroError as error:
            conflict = error.status == 412
            raise
        finally:
            self._recheck_target(name, key, guard, conflict=conflict)
        return "reused"

    def _recheck_target(self, name, key, guard, *, conflict):
        # An unrelated library conflict can be retried from a fresh snapshot
        # only if the approved collection can still be confirmed.
        try:
            self.target(name, key, guard)
        except TargetChanged:
            raise
        except Exception as error:
            if conflict:
                raise TargetChanged from error
            raise

    def _update_membership(self, change, payload, version):
        status, _, body = self._request(
            self._url("items"), method="POST", data=payload,
            headers={"Content-Type": "application/json", "If-Unmodified-Since-Version": str(version)})
        self._check(status)
        result = self._json(body, dict)
        failed = result.get("failed", {})
        if not isinstance(failed, dict) or not isinstance(failed.get("0", {}), dict):
            raise ZoteroError("Invalid membership result")
        if failed:
            code = failed.get("0", {}).get("code")
            if code in (401, 403):
                self.denied = True
            if type(code) is int and code >= 400:
                self._check(code)
            raise ZoteroError("Membership update failed")
        successful = result.get("successful")
        if (result.get("unchanged", {}) != {} or not isinstance(successful, dict)
                or set(successful) != {"0"}):
            raise ZoteroError("Unconfirmed membership update")
        updated = successful["0"]
        self._validate_items([updated])
        actual = updated["data"]
        if (updated["key"] != change["key"] or type(updated.get("version")) is not int
                or updated["version"] <= version
                or actual.get("version", updated["version"]) != updated["version"]
                or actual.get("key", change["key"]) != change["key"]
                or not isinstance(actual.get("collections"), list)
                or set(actual["collections"]) != set(change["collections"])
                or any(field not in actual or actual[field] != value for field, value in change.items()
                       if field not in ("key", "collections", "dateModified"))):
            raise ZoteroError("Unverified membership or item data")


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
