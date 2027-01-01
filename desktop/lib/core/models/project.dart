import 'json_helpers.dart';

class Project {
  const Project({
    required this.id,
    required this.name,
    this.description,
    required this.targetPlatform,
    required this.aspectRatio,
    required this.createdAt,
    required this.updatedAt,
  });

  final String id;
  final String name;
  final String? description;
  final String targetPlatform;
  final String aspectRatio;
  final DateTime createdAt;
  final DateTime updatedAt;

  factory Project.fromJson(Map<String, dynamic> json) {
    return Project(
      id: JsonHelpers.requireString(json, 'id'),
      name: JsonHelpers.requireString(json, 'name'),
      description: JsonHelpers.optionalString(json, 'description'),
      targetPlatform: JsonHelpers.requireString(json, 'target_platform'),
      aspectRatio: JsonHelpers.requireString(json, 'aspect_ratio'),
      createdAt: JsonHelpers.requireDateTime(json, 'created_at'),
      updatedAt: JsonHelpers.requireDateTime(json, 'updated_at'),
    );
  }
}

class ProjectCreateRequest {
  const ProjectCreateRequest({
    required this.name,
    this.description,
    this.targetPlatform = 'youtube_shorts',
    this.aspectRatio = '9:16',
  });

  final String name;
  final String? description;
  final String targetPlatform;
  final String aspectRatio;

  Map<String, dynamic> toJson() => {
        'name': name,
        if (description != null) 'description': description,
        'target_platform': targetPlatform,
        'aspect_ratio': aspectRatio,
      };
}
