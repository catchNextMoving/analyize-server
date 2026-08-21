# Repository Working Agreement

## Pull Requests

When a user requests a pull request:

1. Review all in-scope branch changes and identify every related document, including API contracts, architecture or pipeline descriptions, implementation plans, and operational guides.
2. Verify that those documents describe the current behavior and public contract. Do not assume documentation is current merely because documentation was changed earlier on the branch.
3. If code and documentation are out of sync, update the affected documents before committing. Keep equivalent Korean and English documents synchronized when both exist.
4. Run the relevant tests and final diff checks after the documentation update.
5. Commit the completed code, tests, and documentation, then push the branch and create the pull request. Do not create the pull request while a known documentation mismatch remains.
