using UnityEngine;

namespace PetCompanion.Runtime
{
    [RequireComponent(typeof(ActionRuntime), typeof(AvatarView))]
    public sealed class AvatarActionPresenter : MonoBehaviour
    {
        private ActionRuntime _runtime;
        private AvatarView _view;

        internal static AvatarAngle ResolveAngle(string action)
        {
            switch (action)
            {
                case "walk_to":
                case "withdraw":
                case "play_ball":
                    return AvatarAngle.Side;
                case "look_at":
                case "enter_bed":
                case "turn_in_bed":
                    return AvatarAngle.ThreeQuarter;
                default:
                    return AvatarAngle.Front;
            }
        }

        private void Awake()
        {
            _runtime = GetComponent<ActionRuntime>();
            _view = GetComponent<AvatarView>();
        }

        private void OnEnable()
        {
            _runtime.ActionChanged += Present;
            Present(_runtime.CurrentAction);
        }

        private void OnDisable()
        {
            _runtime.ActionChanged -= Present;
        }

        private void Present(string action)
        {
            _view.TryShow(ResolveAngle(action));
        }
    }
}
