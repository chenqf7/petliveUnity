using System.IO;
using PetCompanion.Runtime;
using UnityEditor.SceneManagement;
using UnityEngine;

namespace PetCompanion.EditorTools
{
    public static class BuildValidationScene
    {
        public static void Create()
        {
            Directory.CreateDirectory(
                Path.Combine(Application.dataPath, "Scenes")
            );
            var scene = EditorSceneManager.NewScene(
                NewSceneSetup.EmptyScene,
                NewSceneMode.Single
            );

            var cameraObject = new GameObject("Main Camera");
            cameraObject.tag = "MainCamera";
            var camera = cameraObject.AddComponent<Camera>();
            camera.orthographic = true;
            camera.orthographicSize = 3.5f;
            camera.backgroundColor =
                new Color(0.16f, 0.13f, 0.12f, 1f);
            cameraObject.transform.position =
                new Vector3(0f, 0f, -10f);

            var pet = new GameObject("Pet");
            var runtime = pet.AddComponent<ActionRuntime>();
            var client = pet.AddComponent<BackendClient>();
            pet.AddComponent<AutonomousLifeLoop>();
            var avatarView = pet.AddComponent<AvatarView>();

            var frontObject = new GameObject("Front");
            frontObject.transform.SetParent(pet.transform, false);
            var front =
                frontObject.AddComponent<SpriteRenderer>();

            var threeQuarterObject =
                new GameObject("ThreeQuarter");
            threeQuarterObject.transform.SetParent(
                pet.transform,
                false
            );
            var threeQuarter =
                threeQuarterObject.AddComponent<SpriteRenderer>();

            var sideObject = new GameObject("Side");
            sideObject.transform.SetParent(pet.transform, false);
            var side = sideObject.AddComponent<SpriteRenderer>();

            avatarView.Configure(front, threeQuarter, side);
            pet.AddComponent<AvatarActionPresenter>();
            var placeholder =
                pet.AddComponent<ValidationAvatarPlaceholder>();
            placeholder.Configure(front, threeQuarter, side);
            var controller =
                pet.AddComponent<ValidationSceneController>();
            controller.Configure(runtime, client, avatarView);

            if (
                !EditorSceneManager.SaveScene(
                    scene,
                    "Assets/Scenes/Validation.unity"
                )
            )
            {
                throw new IOException(
                    "failed to save Assets/Scenes/Validation.unity"
                );
            }
        }
    }
}
