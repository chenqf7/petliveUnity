# P0 Visible Runtime Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Turn the existing string-only Unity validation skeleton into the smallest visible, connected runtime that can switch avatar angles, react to action changes, and execute autonomous selections.

**Architecture:** Keep protocol validation and action selection unchanged. Add a focused `AvatarView` for renderer visibility, an `AvatarActionPresenter` for action-to-angle mapping, and a validation-only procedural placeholder so the generated scene is visible without committing production art. `ActionRuntime` becomes the single action-change source; both server plans and the autonomous loop publish through it.

**Tech Stack:** Unity 6000.3.20f1, C# 9, Unity Test Framework, Python 3.12, pytest source-structure checks.

---

## Scope boundaries

- This batch proves visible wiring; it does not claim production animation quality.
- It does not add accounts, persistence, uploads, voice, Web, or additional action families.
- It does not bypass the native Unity gate. Python structure tests may run now; native EditMode/PlayMode tests remain required before a GO decision.
- Generated validation sprites are runtime-only placeholders and must not enter the identity pipeline or production asset registry.

## File map

```text
clients/unity/PetCompanion/Assets/PetCompanion/Runtime/
├── ActionRuntime.cs                  # publishes every accepted action change
├── AutonomousLifeLoop.cs             # routes local selections through ActionRuntime
├── AvatarView.cs                     # owns front/three-quarter/side renderer visibility
├── AvatarActionPresenter.cs          # maps action IDs to avatar angles
├── ValidationAvatarPlaceholder.cs    # creates disposable runtime-only sprites
├── BackendClient.cs                  # exposes a production coroutine trigger
└── ValidationSceneController.cs      # keyboard/manual validation controls

clients/unity/PetCompanion/Assets/PetCompanion/Editor/
└── BuildValidationScene.cs           # wires all validation components

clients/unity/PetCompanion/Assets/Tests/PlayMode/
└── ActionRuntimeTests.cs             # native behavioral coverage

tests/
└── test_unity_project.py             # immediately runnable structure coverage
```

### Task 1: Add the three-angle avatar view

**Files:**
- Create: `clients/unity/PetCompanion/Assets/PetCompanion/Runtime/AvatarView.cs`
- Modify: `clients/unity/PetCompanion/Assets/Tests/PlayMode/ActionRuntimeTests.cs`
- Modify: `tests/test_unity_project.py`

- [x] **Step 1: Write the failing Python structure test**

Append:

```python
def test_avatar_view_owns_exactly_three_angle_renderers() -> None:
    path = (
        PROJECT
        / "Assets"
        / "PetCompanion"
        / "Runtime"
        / "AvatarView.cs"
    )

    assert path.is_file()
    source = path.read_text(encoding="utf-8")
    assert "public sealed class AvatarView : MonoBehaviour" in source
    assert source.count("[SerializeField]") == 3
    assert "AngleSelector.Select(headingDegrees)" in source
    assert "front.enabled = angle == AvatarAngle.Front" in source
    assert "threeQuarter.enabled = angle == AvatarAngle.ThreeQuarter" in source
    assert "side.enabled = angle == AvatarAngle.Side" in source
```

- [x] **Step 2: Run the focused test and verify RED**

Run:

```bash
.venv/bin/pytest tests/test_unity_project.py::test_avatar_view_owns_exactly_three_angle_renderers -q
```

Expected: FAIL because `AvatarView.cs` does not exist.

- [x] **Step 3: Add native behavioral tests before implementation**

Add a PlayMode test which creates three child `SpriteRenderer` objects, calls `AvatarView.Configure`, then verifies `Show(AvatarAngle.ThreeQuarter)` enables only the three-quarter renderer. Add a second test which calls `SetHeading(90f)` and verifies `CurrentAngle == AvatarAngle.Side`.

- [x] **Step 4: Implement `AvatarView`**

Create:

```csharp
using System;
using UnityEngine;

namespace PetCompanion.Runtime
{
    public sealed class AvatarView : MonoBehaviour
    {
        [SerializeField]
        private SpriteRenderer front;

        [SerializeField]
        private SpriteRenderer threeQuarter;

        [SerializeField]
        private SpriteRenderer side;

        public AvatarAngle CurrentAngle { get; private set; }

        public void Configure(
            SpriteRenderer frontRenderer,
            SpriteRenderer threeQuarterRenderer,
            SpriteRenderer sideRenderer
        )
        {
            front = frontRenderer
                ?? throw new ArgumentNullException(nameof(frontRenderer));
            threeQuarter = threeQuarterRenderer
                ?? throw new ArgumentNullException(
                    nameof(threeQuarterRenderer)
                );
            side = sideRenderer
                ?? throw new ArgumentNullException(nameof(sideRenderer));
            Show(AvatarAngle.Front);
        }

        public void SetHeading(float headingDegrees)
        {
            Show(AngleSelector.Select(headingDegrees));
        }

        public void Show(AvatarAngle angle)
        {
            if (front == null || threeQuarter == null || side == null)
            {
                throw new InvalidOperationException(
                    "AvatarView requires all three renderers"
                );
            }

            front.enabled = angle == AvatarAngle.Front;
            threeQuarter.enabled =
                angle == AvatarAngle.ThreeQuarter;
            side.enabled = angle == AvatarAngle.Side;
            CurrentAngle = angle;
        }

        private void Awake()
        {
            if (front != null && threeQuarter != null && side != null)
            {
                Show(CurrentAngle);
            }
        }
    }
}
```

- [x] **Step 5: Verify GREEN in the available environment**

Run:

```bash
.venv/bin/pytest tests/test_unity_project.py -q
.venv/bin/pytest -q
.venv/bin/ruff check .
git diff --check
```

Expected: 143 Python cases pass and Ruff reports no errors. Record native Unity tests as pending until a trusted Editor is available.

- [x] **Step 6: Commit**

```bash
git add clients/unity/PetCompanion/Assets/PetCompanion/Runtime/AvatarView.cs \
  clients/unity/PetCompanion/Assets/Tests/PlayMode/ActionRuntimeTests.cs \
  tests/test_unity_project.py
git commit -m "feat: add three-angle avatar view"
```

### Task 2: Connect action playback and autonomous behavior to presentation

**Files:**
- Create: `clients/unity/PetCompanion/Assets/PetCompanion/Runtime/AvatarActionPresenter.cs`
- Modify: `clients/unity/PetCompanion/Assets/PetCompanion/Runtime/ActionRuntime.cs`
- Modify: `clients/unity/PetCompanion/Assets/PetCompanion/Runtime/AutonomousLifeLoop.cs`
- Modify: `clients/unity/PetCompanion/Assets/Tests/PlayMode/ActionRuntimeTests.cs`
- Modify: `tests/test_unity_project.py`

- [x] **Step 1: Write the failing structure test**

Append a test that requires:

```python
def test_action_runtime_drives_avatar_and_autonomous_actions() -> None:
    runtime = (
        PROJECT
        / "Assets"
        / "PetCompanion"
        / "Runtime"
        / "ActionRuntime.cs"
    ).read_text(encoding="utf-8")
    life_loop = (
        PROJECT
        / "Assets"
        / "PetCompanion"
        / "Runtime"
        / "AutonomousLifeLoop.cs"
    ).read_text(encoding="utf-8")
    presenter_path = (
        PROJECT
        / "Assets"
        / "PetCompanion"
        / "Runtime"
        / "AvatarActionPresenter.cs"
    )

    assert "public event Action<string> ActionChanged;" in runtime
    assert "internal void PlayLocalAction(string action)" in runtime
    assert "_runtime.PlayLocalAction(selected.Id);" in life_loop
    assert presenter_path.is_file()
    presenter = presenter_path.read_text(encoding="utf-8")
    assert "_runtime.ActionChanged += Present;" in presenter
    assert "_runtime.ActionChanged -= Present;" in presenter
```

- [x] **Step 2: Verify RED**

Run the focused pytest node and require failure because the event, local action route, and presenter do not exist.

- [x] **Step 3: Add native behavioral tests**

Add tests that:

1. Subscribe to `ActionRuntime.ActionChanged`, play the existing two-step plan, and verify the emitted order is `look_at`, `settle`, `idle_observe`.
2. Add `ActionRuntime` and `AutonomousLifeLoop` to one `GameObject`, force a zero test interval, wait one frame, and verify `runtime.CurrentAction` equals the emitted autonomous action.
3. Configure an `AvatarView`, add `AvatarActionPresenter`, call `runtime.PlayLocalAction("walk_to")`, and verify the side renderer is active.

- [x] **Step 4: Implement the action event and local route**

In `ActionRuntime`, add:

```csharp
public event Action<string> ActionChanged;

internal void PlayLocalAction(string action)
{
    StopAllCoroutines();
    var selected = action == "idle_observe"
        || action == "play_ball"
        || action == "settle"
        ? action
        : "idle_observe";
    SetCurrentAction(selected);
}

private void SetCurrentAction(string action)
{
    CurrentAction = action;
    ActionChanged?.Invoke(action);
}
```

Replace every direct `CurrentAction = ...` assignment during playback with `SetCurrentAction(...)`.

In `AutonomousLifeLoop`, add `[RequireComponent(typeof(ActionRuntime))]`, cache the component in `Awake`, and call `_runtime.PlayLocalAction(selected.Id)` before raising `ActionSelected`.

- [x] **Step 5: Implement `AvatarActionPresenter`**

Create a component requiring both `ActionRuntime` and `AvatarView`. Subscribe in `OnEnable`, unsubscribe in `OnDisable`, and map actions as follows:

```text
Side: walk_to, withdraw, play_ball
ThreeQuarter: look_at, enter_bed, turn_in_bed
Front: all remaining allowed actions
```

The presenter must immediately present the runtime's current action when enabled.

- [x] **Step 6: Verify GREEN**

Run the focused pytest test, the complete Python suite, Ruff, and `git diff --check`. Native tests remain pending until Unity is installed.

- [x] **Step 7: Commit**

```bash
git add clients/unity/PetCompanion/Assets/PetCompanion/Runtime \
  clients/unity/PetCompanion/Assets/Tests/PlayMode/ActionRuntimeTests.cs \
  tests/test_unity_project.py
git commit -m "feat: connect autonomous actions to avatar presentation"
```

### Task 3: Generate a visible validation scene and expose runtime triggers

**Files:**
- Create: `clients/unity/PetCompanion/Assets/PetCompanion/Runtime/ValidationAvatarPlaceholder.cs`
- Create: `clients/unity/PetCompanion/Assets/PetCompanion/Runtime/ValidationSceneController.cs`
- Modify: `clients/unity/PetCompanion/Assets/PetCompanion/Runtime/BackendClient.cs`
- Modify: `clients/unity/PetCompanion/Assets/PetCompanion/Editor/BuildValidationScene.cs`
- Modify: `clients/unity/PetCompanion/Assets/Tests/PlayMode/ActionRuntimeTests.cs`
- Modify: `tests/test_unity_project.py`

- [x] **Step 1: Write the failing structure test**

Require the scene generator to add and configure `AvatarView`, `AvatarActionPresenter`, `ValidationAvatarPlaceholder`, and `ValidationSceneController`. Require `BackendClient` to expose `public void Direct(string userInput)` which starts `DirectForTest`.

- [x] **Step 2: Verify RED**

Run the focused pytest node and require failure against the current scene generator.

- [x] **Step 3: Add native tests**

Add tests which:

1. Activate a configured `ValidationAvatarPlaceholder` and verify all three renderers receive non-null sprites.
2. Call `ValidationSceneController.PlayDemo()` and verify the runtime starts at `look_at`.
3. Call `BackendClient.Direct` only through a disabled object or an invalid local base URL, then verify the public method exists without creating duplicate request coroutines.

- [x] **Step 4: Implement the disposable placeholder**

`ValidationAvatarPlaceholder` must accept the three renderers through `Configure`. In `Awake`, create one small RGBA texture and `Sprite` per renderer, draw a simple opaque cat-like silhouette on a transparent background, assign distinct warm-neutral colors, and retain ownership of the generated textures/sprites. In `OnDestroy`, destroy only the resources it created.

- [x] **Step 5: Add validation controls**

`ValidationSceneController` must:

- hold `ActionRuntime`, `BackendClient`, and `AvatarView` references;
- expose `Configure`;
- expose `PlayDemo()` using a valid local ActionPlan containing `look_at`, `walk_to`, `enter_bed`, `turn_in_bed`, and `settle`;
- expose `RequestDirector()` calling `BackendClient.Direct("go to your favorite bed and settle")`;
- map keys `1`, `2`, `3` to the three angles, `Space` to `PlayDemo`, and `R` to `RequestDirector`.

- [x] **Step 6: Expose the production request trigger**

Add:

```csharp
public void Direct(string userInput)
{
    StartCoroutine(DirectForTest(userInput));
}
```

Keep `DirectForTest` for deterministic PlayMode coroutine tests.

- [x] **Step 7: Wire the scene generator**

Build the component graph:

```text
Pet
├── ActionRuntime
├── BackendClient
├── AutonomousLifeLoop
├── AvatarView
├── AvatarActionPresenter
├── ValidationAvatarPlaceholder
├── ValidationSceneController
├── Front/SpriteRenderer
├── ThreeQuarter/SpriteRenderer
└── Side/SpriteRenderer
```

Set the camera background and orthographic size, configure the three-renderer components, and configure the validation controller.

- [x] **Step 8: Verify GREEN**

Run:

```bash
.venv/bin/pytest -q
.venv/bin/ruff check .
git diff --check
UNITY_DRY_RUN=1 scripts/unity.sh test editmode
UNITY_DRY_RUN=1 scripts/unity.sh test playmode
```

Expected: all Python tests and lint pass; both Unity commands render valid dry-run invocations. Native Unity XML and the generated scene remain required before changing the NO-GO decision.

- [x] **Step 9: Commit**

```bash
git add clients/unity/PetCompanion/Assets tests/test_unity_project.py
git commit -m "feat: wire visible Unity validation scene"
```

## Plan self-review

- The batch covers the immediate visible-runtime gap without introducing production art or unrelated platform work.
- All new runtime behavior has a Python RED/GREEN structure test and a native Unity behavioral test.
- `ActionRuntime` remains the sole action-change source; the autonomous loop and server path do not update the view directly.
- The validation-only sprite factory owns and disposes its generated resources.
- The existing NO-GO report remains authoritative until trusted Unity XML and a scene recording exist.
