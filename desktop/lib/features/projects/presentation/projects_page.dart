import 'package:flutter/material.dart';

import '../../../shared/widgets/placeholder_page.dart';

class ProjectsPage extends StatelessWidget {
  const ProjectsPage({super.key});

  @override
  Widget build(BuildContext context) {
    return const PlaceholderPage(
      title: 'Projects',
      description:
          'Create, organize, and manage short-form video production projects for Shorts, Reels, and TikTok.',
      icon: Icons.folder_outlined,
    );
  }
}
