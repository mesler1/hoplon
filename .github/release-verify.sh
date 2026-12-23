#!/usr/bin/env bash
# The Release workflow's tag checks, kept in one script so a test can run them.
#
#   release-verify.sh verify TAG ALLOWED_SIGNERS
#       Run in a repo that already has refs/tags/TAG. Refuses unless TAG is a
#       strict hoplon-vX.Y.Z name, an annotated tag that verifies against
#       ALLOWED_SIGNERS, whose signed "tag" line is TAG itself, and that points
#       straight at a commit. Prints two lines: "COMMIT=<sha>" and "TAGOBJ=<sha>".
#   release-verify.sh recheck TAG TAGOBJ [REMOTE]
#       Refuses unless REMOTE (default origin) still has refs/tags/TAG naming
#       the tag object TAGOBJ that verify checked.
set -euo pipefail

die() { echo "release-verify: $*" >&2; exit 1; }

cmd=${1:-}
tag=${2:-}
[[ $tag =~ ^hoplon-v[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "not a release tag name: $tag"
ref="refs/tags/$tag"

case $cmd in
verify)
    signers=${3:-}
    [[ -f $signers ]] || die "no allowed signers file: $signers"
    tagobj=$(git rev-parse --verify "$ref") || die "no tag $tag here"
    [[ $(git cat-file -t "$tagobj") == tag ]] || die "$tag is not an annotated tag"
    git -c gpg.format=ssh -c gpg.ssh.allowedSignersFile="$signers" verify-tag "$ref" ||
        die "$tag is not signed by an allowed key"
    # verify-tag does not look at the name inside the signed object, so a signed
    # hoplon-v4.1.0 tag pushed as hoplon-v4.2.0 would pass it. Read the header
    # only (up to the first blank line), never the message.
    inside=$(git cat-file tag "$ref" | sed -n '/^$/q;s/^tag //p')
    [[ $inside == "$tag" ]] || die "signed tag is named '$inside', not '$tag'"
    [[ $(git cat-file tag "$ref" | sed -n 's/^type //p;/^$/q' | head -n1) == commit ]] ||
        die "$tag does not point straight at a commit"
    commit=$(git rev-parse --verify "$ref^{commit}")
    echo "COMMIT=$commit"
    echo "TAGOBJ=$tagobj"
    ;;
recheck)
    tagobj=${3:-}
    remote=${4:-origin}
    [[ $tagobj =~ ^[0-9a-f]{40,64}$ ]] || die "not a tag object id: $tagobj"
    now=$(git ls-remote "$remote" "$ref" | awk -v r="$ref" '$2 == r {print $1}')
    [[ $now == "$tagobj" ]] || die "$ref on $remote is '$now', not the verified $tagobj"
    ;;
*)
    die "usage: release-verify.sh verify TAG SIGNERS | recheck TAG TAGOBJ [REMOTE]"
    ;;
esac
