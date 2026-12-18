Output assets/demo.gif
Require subjectpurge
Require python

Set FontSize 14
Set Width 1100
Set Height 680
Set Padding 24
Set Theme { "background": "#1D1D1F" }
Set TypingSpeed 12ms

# 1. seed a 3-store agent-memory fixture (7 residues: SQLite x3 + Chroma x2 + trace x2)
Type "rm -rf /tmp/subjectpurge-demo && python examples/seed_demo.py /tmp/subjectpurge-demo"
Enter
Sleep 2s

# 2. scan — locate every PII residue of the subject across the registered stores
Type "subjectpurge scan --subject 13800138000 --config /tmp/subjectpurge-demo/stores.yaml --out /tmp/subjectpurge-demo/residue_map.json"
Enter
Sleep 2s

# 3. peek at the residue map (first hit only — the rest scroll past)
Type "python examples/show_map.py /tmp/subjectpurge-demo/residue_map.json"
Enter
Sleep 2s

# 4. purge with confirmation — delete every hit and append the hash-chained lineage ledger
Type "subjectpurge purge --subject 13800138000 --config /tmp/subjectpurge-demo/stores.yaml --confirm --residue /tmp/subjectpurge-demo/residue_map.json --out /tmp/subjectpurge-demo/lineage.jsonl"
Enter
Sleep 2s

# 5. audit — sign the latest purge record with ed25519 and render the 等保2.0 report
Type "SUBJECTPURGE_AUDIT_KEY=/tmp/subjectpurge-demo/audit_key.pem subjectpurge audit --subject 13800138000 --residue /tmp/subjectpurge-demo/residue_map.json --lineage /tmp/subjectpurge-demo/lineage.jsonl --out /tmp/subjectpurge-demo/audit_proof.json"
Enter
Sleep 2s

# 6. verify — offline ed25519 signature check
Type "subjectpurge verify /tmp/subjectpurge-demo/audit_proof.json"
Enter
Sleep 2s
