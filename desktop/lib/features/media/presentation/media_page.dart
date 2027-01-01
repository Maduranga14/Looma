import 'package:flutter/material.dart';

import '../../../shared/widgets/placeholder_page.dart';

class MediaPage extends StatelessWidget {
  const MediaPage({super.key});

  @override
  Widget build(BuildContext context) {
    return const PlaceholderPage(
      title: 'Media',
      description:
          'Import local video assets, inspect technical stream metadata, and manage project media libraries.',
      icon: Icons.perm_media_outlined,
    );
  }
}
