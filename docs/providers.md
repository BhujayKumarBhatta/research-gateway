# Providers

Each source reports whether it is enabled, configured, and actually available. “Unavailable” is an honest state, not a reason to scrape a website or silently substitute another database.

| Source | V0.1 behavior | Credential | Saved metadata |
|---|---|---|---|
| Scopus | Official Search API, full count/search/save | Elsevier API key | Minimal licensed raw metadata; normalized fields retained |
| arXiv | Official Atom API, paced requests | None | Open metadata and abstract |
| ACL Anthology | Local index built from official data | None | Open metadata and abstract |
| IEEE Xplore | [Official Metadata API](https://developer.ieee.org/docs/read/Metadata_API_details), including one-based paging, filters, and sorting | IEEE API key plus active approval | Minimal licensed raw metadata |
| Web of Science Starter | [Official Starter API](https://developer.clarivate.com/apis/wos-starter/swagger), including `/documents`, `q`, `db`, `limit`, and `page` | Clarivate key plus active Starter approval | Minimal licensed raw metadata |
| Web of Science Expanded | [Official Expanded API](https://developer.clarivate.com/apis/wos/swagger), including `databaseId`, `usrQuery`, `count`, and `firstRecord` | Clarivate key plus active Expanded approval | Minimal licensed raw metadata |
| ACM Digital Library | Unavailable until a supported official search mechanism is verified | Unknown | None |
| Zotero | Approved-item and final-corpus workflow with guarded collection, tag, citation, and deletion tools | Library-scoped key | Durable bidirectional item links and manuscript citation provenance; no PDF uploads |
| GitHub | Reads and branch-to-commit-to-pull-request writes | Fine-grained token | Safe operation summaries; no force/delete/merge/settings writes |

Scopus is the mandatory live scholarly source for release. arXiv and ACL are the open-source release checks. IEEE and both Web of Science contracts always run against deterministic fixtures in CI. Their live checks run only when the corresponding external approval is active; otherwise the command reports that the live test is deferred instead of misreporting an implementation failure.

Publication type and review status are separate fields. “Preprint” means the work was
shared before a journal or conference review decision, such as an arXiv record.
“Peer reviewed” is assigned only when provider metadata identifies a journal article,
review, or conference paper. Ambiguous records remain `unknown`.

## Zotero read and write checks

`zotero_search` returns the Zotero `item_key` with each bibliographic result. Pass that
same key to `zotero_get_item` to read the exact item. `zotero_credential_status` reads
Zotero's current-key metadata and reports effective library read, write, and note
permissions without returning the API key.

Final-corpus synchronization does not require a collection. When both collection
settings are empty, Research Gateway writes the bibliographic item to the library
root and stores the returned item key beside the local evidence record. A repeated
sync sees that durable link and does not create a duplicate. Zotero can return HTTP
200 for a batch in which an individual item failed; Research Gateway checks every
item result and records such a write as failed with a safe status, category,
operation, and stage.

The complete approved-reference workflow is described in [Zotero research and bibliography workflow](zotero.md). Collection and item deletion are available only behind a dry run, version protection, non-empty checks, and attachment refusal.

## IEEE article access

The [IEEE Metadata API](https://developer.ieee.org/docs/read/Metadata_API_responses)
identifies a record and its access label. Only a successful, validated body from
the [IEEE Open Access API](https://developer.ieee.org/io-docs) confirms that the
configured key can retrieve that article through this route. Sign-in access in
a browser may differ. The gateway never requests a billing token, buys an
article, scrapes a page or follows a redirect with the key.

Use the existing approved, enabled IEEE settings in the global configuration.
A local check can run from an isolated checkout while the service stays up.
Replace ARTICLE_NUMBER with one numeric IEEE Xplore ID.

~~~bash
uv run --frozen research-gateway ieee-full-text ARTICLE_NUMBER
uv run --frozen research-gateway ieee-full-text ARTICLE_NUMBER --output /private/path/paper.txt
~~~

Each invocation checks the exact metadata ID and requests the XML once.
The first command reports a JSON receipt and discards the text. The second
writes the normalized UTF-8 body to a new file only when access succeeds.
Choose an existing private directory outside any repository. Respect the
article's license. On POSIX the new file is owner-only. Verify the file
against the receipt's SHA-256. The body can include headings, tables and
captions. Images, page layout and equations may require the publisher PDF.
This API does not generate a PDF.

For MCP use **ieee_full_text** with a string article_number. The default
check_only=true returns a receipt. Use check_only=false to read untrusted
article text with an optional zero-based offset and a limit of 1 to 32000
characters. Follow next_offset until null. Each read fetches the article
again. Check the digest between pages. MCP cannot choose a local path.
No text enters SQLite, search history, the audit log, Zotero or exports.
Restart the gateway on the updated checkout and refresh the client tool list
to make the new MCP tool visible.

| Result | Interpretation |
| --- | --- |
| available | The key-only API returned a readable article body. |
| access_denied / authentication_error | Inspect the stage and HTTP status. Check provider entitlement or credentials locally. |
| unavailable | No matching record or the requested body was unavailable through this API. |
| provider_payload_error | No verified body. An HTML page, unsupported XML, wrong identifier, or document over 8 MiB is inconclusive. |
| configuration_error | Check the approved global settings and official IEEE HTTPS origin. |
| provider_timeout / transport_error / rate_limit_error / provider_error | The check is inconclusive. Retry later as appropriate. |

The CLI returns 0 for verified access, 1 for an unsuccessful provider check,
and 2 on invalid input or file-output failure. For diagnosis, repeat with
a known open-access paper as a control. Do not supply a key in command
arguments or share config contents.
