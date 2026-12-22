using UnrealBuildTool;

public class InfHeartUnrealEditor : ModuleRules
{
	public InfHeartUnrealEditor(ReadOnlyTargetRules Target) : base(Target)
	{
		PCHUsage = ModuleRules.PCHUsageMode.UseExplicitOrSharedPCHs;

		PublicDependencyModuleNames.AddRange(
			new string[]
			{
				"Core",
			}
		);

		PrivateDependencyModuleNames.AddRange(
			new string[]
			{
				"ApplicationCore",
				"AssetRegistry",
				"AssetTools",
				"BlueprintGraph",
				"ContentBrowser",
				"CoreUObject",
				"DynamicMesh",
				"EditorFramework",
				"EditorScriptingUtilities",
				"EditorSubsystem",
				"Engine",
				"EnhancedInput",
				"Foliage",
				"GeometryFramework",
				"GeometryScriptingCore",
				"HTTP",
				"ImageCore",
				"ImageWrapper",
				"InputCore",
				"Json",
				"JsonUtilities",
				"Kismet",
				"LevelEditor",
				"MaterialEditor",
				"MessageLog",
				"ModelContextProtocol",
				"ModelContextProtocolEngine",
				"PhysicsCore",
				"Projects",
				"RenderCore",
				"RHI",
				"SceneOutliner",
				"Slate",
				"SlateCore",
				"Sockets",
				"StaticMeshEditor",
				"ToolMenus",
				"ToolsetCore",
				"ToolsetRegistry",
				"ToolsetRegistryEditor",
				"UnrealEd",
				"WebBrowser",
				"WorkspaceMenuStructure",
			}
		);

		if (Target.Platform == UnrealTargetPlatform.Win64)
		{
			PrivateDependencyModuleNames.Add("LiveCoding");
		}
	}
}
