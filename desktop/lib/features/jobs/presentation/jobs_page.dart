import 'package:flutter/material.dart';

import '../../../shared/widgets/placeholder_page.dart';

class JobsPage extends StatelessWidget {
  const JobsPage({super.key});

  @override
  Widget build(BuildContext context) {
    return const PlaceholderPage(
      title: 'Jobs',
      description:
          'Monitor queued, running, and completed background media and export jobs in real time.',
      icon: Icons.work_history_outlined,
    );
  }
}
