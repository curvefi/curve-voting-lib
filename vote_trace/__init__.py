"""What a vote does, as data, and what shows it. Apart from `voting`, which builds votes.

    document.py   the document of a vote: its format, the script, the decoder, the check (`verify`);
                  and its facts (`facts`): the little that is passed on, read back into a document
    names.py      the names of the addresses of a document, from the lists of Curve and the explorers
    readings.py   how a value reads: a fee as a percentage, a gauge type by its name
    record.py     a vote that is being built, recorded as a document (`vote()` of `voting` yields the recorder)
    read.py       a vote that is on chain, or given as its facts, read and simulated
    write.py      a vote written as a script: its form, what runs it, and what holds it against the vote
    store.py      the documents kept on disk, and the list of the latest votes
    share.py      the facts of a vote under a key (their IPFS hash), to pass the key on
    viewer/       what shows a document: text.py for the terminal (the `vote-trace` command, and vim),
                  preview.py and vote-trace.js for the browser

A document is shown with nothing but itself: `document`, `names`, `readings`, `store` (for a vote it holds) and
`viewer` load neither `voting` nor `boa`. `record`, `read` and `write` simulate, and load both.
"""
