from pet_companion.behavior.context import MemoryRecord, build_context


def test_context_excludes_simulated_behavior_from_real_habits() -> None:
    memories = [
        MemoryRecord("habit:observe_first", "confirmed", "user", 1.0),
        MemoryRecord("habit:plays_ball", "observation", "simulation", 0.9),
        MemoryRecord("habit:likes_bed", "observation", "video", 0.8),
    ]

    context = build_context("come rest", memories, max_memories=3)

    assert [item["id"] for item in context["memories"]] == [
        "habit:observe_first",
        "habit:likes_bed",
    ]


def test_context_prefers_confirmed_then_confidence() -> None:
    memories = [
        MemoryRecord("habit:a", "observation", "video", 0.95),
        MemoryRecord("habit:b", "confirmed", "user", 0.60),
    ]

    context = build_context("hello", memories, max_memories=1)

    assert context["memories"][0]["id"] == "habit:b"
