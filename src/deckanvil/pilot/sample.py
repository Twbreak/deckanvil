"""設定頁「測試」用的固定範例：對手只剩 3 點生命，手上有 Lightning Strike，正解是直接打對手。"""

SAMPLE_HELLO = {
    "type": "hello", "game": 0, "seat": 0, "seed": None,
    "players": [
        {"ref": "p0", "name": "Pilot(1)-Mono Red", "deck": "Mono Red Aggro", "pilot": "agent"},
        {"ref": "p1", "name": "Ai(2)-Azorius Control", "deck": "Azorius Control", "pilot": "forge"},
    ],
    "deck": [
        {"name": "Monastery Swiftspear", "count": 4, "cost": "{R}", "type": "Creature - Human Monk",
         "text": "Haste\nProwess (Whenever you cast a noncreature spell, this creature gets +1/+1 until end of turn.)"},
        {"name": "Lightning Strike", "count": 4, "cost": "{1}{R}", "type": "Instant",
         "text": "Lightning Strike deals 3 damage to any target."},
        {"name": "Mountain", "count": 20, "cost": "", "type": "Basic Land - Mountain", "text": "({T}: Add {R}.)"},
    ],
}

SAMPLE_REQUEST = {
    "type": "decide", "id": 1, "seat": 0, "kind": "priority", "attempt": 1, "log_index": 0,
    "state": {
        "turn": 7, "active": "you", "phase": "MAIN1",
        "you": {"ref": "p0", "life": 12, "library": 45, "lands_played_this_turn": 1,
                "hand": [{"id": 31, "name": "Lightning Strike"}, {"id": 32, "name": "Monastery Swiftspear"}],
                "graveyard": [], "exile": []},
        "opponent": {"ref": "p1", "life": 3, "hand_count": 4, "library": 44, "graveyard": [], "exile": []},
        "battlefield": {
            "you": [{"id": 11, "name": "Mountain"}, {"id": 12, "name": "Mountain"}, {"id": 13, "name": "Mountain"},
                    {"id": 14, "name": "Mountain"}],
            "opponent": [{"id": 41, "name": "Plains"}, {"id": 42, "name": "Island"}, {"id": 43, "name": "Island"},
                         {"id": 44, "name": "Plains", "tapped": True}],
        },
        "stack": [],
    },
    "recent": ["對手施放了 Memory Deluge，抽了牌。"],
    "card_texts": {},
    "actions": [
        {"id": "a1", "kind": "spell", "card": 31, "name": "Lightning Strike", "cost": "{1}{R}", "from": "Hand",
         "text": "Lightning Strike deals 3 damage to any target.",
         "targets": [{"slot": 0, "min": 1, "max": 1, "for": "",
                      "candidates": [{"ref": "p0", "text": "你自己（Pilot(1)-Mono Red，生命 12）"}, {"ref": "p1", "text": "對手（Ai(2)-Azorius Control，生命 3）"}]}]},
        {"id": "a2", "kind": "spell", "card": 32, "name": "Monastery Swiftspear", "cost": "{R}", "from": "Hand",
         "text": "Haste / Prowess"},
        {"id": "pass", "text": "讓過（進入下一個步驟）"},
    ],
}

SAMPLE_EXPECTED = {"action": "a1", "targets": [["p1"]], "text": "Lightning Strike 打對手（對手 3 點生命，直接獲勝）"}
