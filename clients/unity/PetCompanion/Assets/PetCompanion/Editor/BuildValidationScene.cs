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
            cameraObject.transform.position =
                new Vector3(0f, 0f, -10f);

            var pet = new GameObject("Pet");
            pet.AddComponent<ActionRuntime>();
            pet.AddComponent<BackendClient>();
            pet.AddComponent<AutonomousLifeLoop>();

            foreach (
                var viewName in new[]
                {
                    "Front",
                    "ThreeQuarter",
                    "Side",
                }
            )
            {
                var view = new GameObject(viewName);
                view.transform.SetParent(pet.transform, false);
                view.AddComponent<SpriteRenderer>();
            }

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
