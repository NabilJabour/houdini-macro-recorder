"""Rules: a recorded edit generalised into a reusable one.

schema.json  the rule format (match / actions / parm_map)
derive       recording -> rule (milliseconds)
generalize   builds the rule with derive and checks it before it can touch a scene
matcher      find every match of a rule in the scene (dry run, nothing changed)
apply        apply a rule in one undo group; export a standalone shelf script
hparms       parameter / node-type helpers shared by the above
"""
