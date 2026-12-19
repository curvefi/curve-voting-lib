"""What a vote does, as data, and what shows it. Apart from `voting`, which builds votes.

    document.py   the document of a vote: its format, the script, the decoder, the check (`verify`)
    names.py      the names of the addresses of a document, from the lists of Curve and the explorers
    readings.py   how a value reads: a fee as a percentage, a gauge type by its name
    record.py     a vote that is being built, recorded as a document (`vote()` of `voting` yields the recorder)
    read.py       a vote that is on chain, read and simulated
    store.py      the documents kept on disk, and the list of the latest votes
    share.py      a document under a key (its IPFS hash), to pass the key on and not the document
    viewer/       what shows a document: text.py for the terminal (the `vote-trace` command, and vim),
                  preview.py and vote-trace.js for the browser

A document is shown with nothing but itself: `document`, `names`, `readings`, `store` (for a vote it holds) and
`viewer` load neither `voting` nor `boa`. `record` and `read` simulate, and load both.
"""
