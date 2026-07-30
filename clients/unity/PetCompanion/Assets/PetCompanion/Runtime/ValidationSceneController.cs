using UnityEngine;

namespace PetCompanion.Runtime
{
    [
        RequireComponent(
            typeof(ActionRuntime),
            typeof(BackendClient),
            typeof(AvatarView)
        )
    ]
    public sealed class ValidationSceneController : MonoBehaviour
    {
        private const string DemoPlanJson =
            "{\"schema_version\":\"1.0\","
            + "\"plan_id\":\"validation-favorite-bed\","
            + "\"source\":\"interactive\","
            + "\"steps\":["
            + "{\"action\":\"look_at\",\"duration_ms\":800},"
            + "{\"action\":\"walk_to\",\"speed\":0.58,"
            + "\"target\":\"favorite_bed\"},"
            + "{\"action\":\"enter_bed\",\"variant\":\"open\"},"
            + "{\"action\":\"turn_in_bed\",\"loops\":1},"
            + "{\"action\":\"settle\",\"tail_speed\":0.22}"
            + "],"
            + "\"interrupt_policy\":\"at_safe_transition\","
            + "\"fallback_action\":\"idle_observe\"}";

        [SerializeField] private ActionRuntime runtime;
        [SerializeField] private BackendClient client;
        [SerializeField] private AvatarView view;

        public void Configure(
            ActionRuntime actionRuntime,
            BackendClient backendClient,
            AvatarView avatarView
        )
        {
            runtime = actionRuntime;
            client = backendClient;
            view = avatarView;
        }

        public void PlayDemo()
        {
            EnsureComponents();
            if (runtime != null)
            {
                runtime.PlayJson(DemoPlanJson);
            }
        }

        public void RequestDirector()
        {
            EnsureComponents();
            if (client != null)
            {
                client.Direct(
                    "go to your favorite bed and settle"
                );
            }
        }

        private void Awake()
        {
            EnsureComponents();
        }

        private void Update()
        {
            if (Input.GetKeyDown(KeyCode.Alpha1))
            {
                SetAngle(AvatarAngle.Front);
            }
            if (Input.GetKeyDown(KeyCode.Alpha2))
            {
                SetAngle(AvatarAngle.ThreeQuarter);
            }
            if (Input.GetKeyDown(KeyCode.Alpha3))
            {
                SetAngle(AvatarAngle.Side);
            }
            if (Input.GetKeyDown(KeyCode.Space))
            {
                PlayDemo();
            }
            if (Input.GetKeyDown(KeyCode.R))
            {
                RequestDirector();
            }
        }

        private void SetAngle(AvatarAngle angle)
        {
            EnsureComponents();
            if (view != null)
            {
                view.TryShow(angle);
            }
        }

        private void EnsureComponents()
        {
            if (runtime == null)
            {
                runtime = GetComponent<ActionRuntime>();
            }
            if (client == null)
            {
                client = GetComponent<BackendClient>();
            }
            if (view == null)
            {
                view = GetComponent<AvatarView>();
            }
        }
    }
}
