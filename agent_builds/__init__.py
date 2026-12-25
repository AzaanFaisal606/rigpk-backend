"""
Agent Builds: 12 PC builds curated once a week from the parts we track.

    menu.py     what the agent picks from (one shared shortlist)
    prompt.md   what the agent is told
    checker.py  the build rules, plain maths, no network
    live.py     live stock and price for the picks
    publish.py  the weekly publish and the midweek check, the only writers
    source.py   where the data comes from, read-only

`python -m agent_builds --help` runs each step.
"""
