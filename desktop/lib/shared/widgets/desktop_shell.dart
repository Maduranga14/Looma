import 'package:flutter/material.dart';
import 'package:flutter_riverpod/flutter_riverpod.dart';
import 'package:go_router/go_router.dart';

import '../../app/router/app_routes.dart';
import '../../app/theme/app_colors.dart';
import '../../app/theme/app_dimensions.dart';
import '../../core/config/app_config.dart';
import '../../core/connection/backend_connection_state.dart';
import '../../core/connection/connection_providers.dart';

/// Navigation destination metadata rendered in the desktop sidebar.
class DesktopNavItem {
  const DesktopNavItem({
    required this.route,
    required this.label,
    required this.icon,
    required this.selectedIcon,
  });

  final String route;
  final String label;
  final IconData icon;
  final IconData selectedIcon;
}

const List<DesktopNavItem> kDesktopNavItems = [
  DesktopNavItem(
    route: AppRoutes.dashboard,
    label: 'Dashboard',
    icon: Icons.dashboard_outlined,
    selectedIcon: Icons.dashboard_rounded,
  ),
  DesktopNavItem(
    route: AppRoutes.projects,
    label: 'Projects',
    icon: Icons.folder_outlined,
    selectedIcon: Icons.folder_rounded,
  ),
  DesktopNavItem(
    route: AppRoutes.media,
    label: 'Media',
    icon: Icons.perm_media_outlined,
    selectedIcon: Icons.perm_media_rounded,
  ),
  DesktopNavItem(
    route: AppRoutes.exports,
    label: 'Exports',
    icon: Icons.movie_creation_outlined,
    selectedIcon: Icons.movie_creation_rounded,
  ),
  DesktopNavItem(
    route: AppRoutes.jobs,
    label: 'Jobs',
    icon: Icons.work_history_outlined,
    selectedIcon: Icons.work_history_rounded,
  ),
  DesktopNavItem(
    route: AppRoutes.settings,
    label: 'Settings',
    icon: Icons.settings_outlined,
    selectedIcon: Icons.settings_rounded,
  ),
];

/// Reusable desktop shell with fixed sidebar, top bar, and expandable content.
class DesktopShell extends ConsumerWidget {
  const DesktopShell({
    super.key,
    required this.currentLocation,
    required this.pageTitle,
    required this.child,
  });

  static const Key sidebarKey = Key('desktop_sidebar');
  static const Key topBarKey = Key('desktop_top_bar');

  final String currentLocation;
  final String pageTitle;
  final Widget child;

  @override
  Widget build(BuildContext context, WidgetRef ref) {
    final config = ref.watch(appConfigProvider);
    final connectionState = ref.watch(backendConnectionProvider);

    return Scaffold(
      backgroundColor: AppColors.background,
      body: Row(
        children: [
          _DesktopSidebar(
            appName: config.appName,
            currentLocation: currentLocation,
          ),
          const VerticalDivider(width: AppDimensions.borderWidth),
          Expanded(
            child: Column(
              crossAxisAlignment: CrossAxisAlignment.stretch,
              children: [
                _DesktopTopBar(
                  title: pageTitle,
                  connectionState: connectionState,
                ),
                const Divider(height: AppDimensions.borderWidth),
                Expanded(child: child),
              ],
            ),
          ),
        ],
      ),
    );
  }
}

class _DesktopSidebar extends StatelessWidget {
  const _DesktopSidebar({
    required this.appName,
    required this.currentLocation,
  });

  final String appName;
  final String currentLocation;

  @override
  Widget build(BuildContext context) {
    return Container(
      key: DesktopShell.sidebarKey,
      width: AppDimensions.sidebarWidth,
      color: AppColors.surface,
      child: Column(
        crossAxisAlignment: CrossAxisAlignment.stretch,
        children: [
          SizedBox(
            height: AppDimensions.topBarHeight,
            child: Padding(
              padding: const EdgeInsets.symmetric(
                horizontal: AppDimensions.spaceMd,
              ),
              child: Row(
                children: [
                  Container(
                    width: 28,
                    height: 28,
                    decoration: BoxDecoration(
                      color: AppColors.primaryAccent,
                      borderRadius: BorderRadius.circular(AppDimensions.radiusSm),
                    ),
                    child: const Icon(
                      Icons.play_arrow_rounded,
                      size: 18,
                      color: AppColors.textPrimary,
                    ),
                  ),
                  const SizedBox(width: AppDimensions.spaceSm),
                  Expanded(
                    child: Text(
                      appName,
                      style: Theme.of(context).textTheme.titleMedium,
                      overflow: TextOverflow.ellipsis,
                    ),
                  ),
                ],
              ),
            ),
          ),
          const Divider(height: AppDimensions.borderWidth),
          Expanded(
            child: ListView.separated(
              padding: const EdgeInsets.all(AppDimensions.spaceSm),
              itemCount: kDesktopNavItems.length,
              separatorBuilder: (context, index) =>
                  const SizedBox(height: AppDimensions.spaceXs),
              itemBuilder: (context, index) {
                final item = kDesktopNavItems[index];
                final isSelected = currentLocation == item.route ||
                    currentLocation.startsWith('${item.route}/');

                return _SidebarNavTile(
                  item: item,
                  selected: isSelected,
                  onTap: () => context.go(item.route),
                );
              },
            ),
          ),
        ],
      ),
    );
  }
}

class _SidebarNavTile extends StatelessWidget {
  const _SidebarNavTile({
    required this.item,
    required this.selected,
    required this.onTap,
  });

  final DesktopNavItem item;
  final bool selected;
  final VoidCallback onTap;

  @override
  Widget build(BuildContext context) {
    final foreground =
        selected ? AppColors.textPrimary : AppColors.textSecondary;

    return Semantics(
      button: true,
      selected: selected,
      label: item.label,
      child: Material(
        color: selected ? AppColors.primaryAccentMuted : Colors.transparent,
        borderRadius: BorderRadius.circular(AppDimensions.radiusMd),
        child: InkWell(
          borderRadius: BorderRadius.circular(AppDimensions.radiusMd),
          onTap: onTap,
          child: ExcludeSemantics(
            child: Padding(
              padding: const EdgeInsets.symmetric(
                horizontal: AppDimensions.spaceMd,
                vertical: 10,
              ),
              child: Row(
                children: [
                  Icon(
                    selected ? item.selectedIcon : item.icon,
                    size: 18,
                    color: selected ? AppColors.primaryAccent : foreground,
                  ),
                  const SizedBox(width: AppDimensions.spaceSm + 2),
                  Expanded(
                    child: Text(
                      item.label,
                      style: Theme.of(context).textTheme.labelLarge?.copyWith(
                            color: foreground,
                            fontWeight:
                                selected ? FontWeight.w600 : FontWeight.w500,
                          ),
                      overflow: TextOverflow.ellipsis,
                    ),
                  ),
                ],
              ),
            ),
          ),
        ),
      ),
    );
  }
}

class _DesktopTopBar extends StatelessWidget {
  const _DesktopTopBar({
    required this.title,
    required this.connectionState,
  });

  final String title;
  final BackendConnectionState connectionState;

  @override
  Widget build(BuildContext context) {
    return Container(
      key: DesktopShell.topBarKey,
      height: AppDimensions.topBarHeight,
      color: AppColors.surface,
      padding: const EdgeInsets.symmetric(horizontal: AppDimensions.spaceLg),
      child: Row(
        children: [
          Expanded(
            child: Text(
              title,
              style: Theme.of(context).textTheme.titleMedium,
              overflow: TextOverflow.ellipsis,
            ),
          ),
          const SizedBox(width: AppDimensions.spaceMd),
          _ConnectionStatusBadge(state: connectionState),
        ],
      ),
    );
  }
}

class _ConnectionStatusBadge extends StatelessWidget {
  const _ConnectionStatusBadge({required this.state});

  final BackendConnectionState state;

  Color _dotColor() {
    switch (state.status) {
      case BackendConnectionStatus.connected:
        return const Color(0xFF22C55E);
      case BackendConnectionStatus.connecting:
      case BackendConnectionStatus.reconnecting:
        return AppColors.primaryAccent;
      case BackendConnectionStatus.authenticationFailed:
      case BackendConnectionStatus.backendUnavailable:
      case BackendConnectionStatus.error:
        return AppColors.error;
      case BackendConnectionStatus.disconnected:
        return AppColors.textMuted;
    }
  }

  @override
  Widget build(BuildContext context) {
    return Container(
      padding: const EdgeInsets.symmetric(
        horizontal: AppDimensions.spaceSm + 2,
        vertical: AppDimensions.spaceXs,
      ),
      decoration: BoxDecoration(
        color: AppColors.surfaceElevated,
        borderRadius: BorderRadius.circular(AppDimensions.radiusSm),
        border: Border.all(
          color: AppColors.border,
          width: AppDimensions.borderWidth,
        ),
      ),
      child: Row(
        mainAxisSize: MainAxisSize.min,
        children: [
          Container(
            width: 8,
            height: 8,
            decoration: BoxDecoration(
              color: _dotColor(),
              shape: BoxShape.circle,
            ),
          ),
          const SizedBox(width: AppDimensions.spaceSm),
          Text(
            state.label,
            style: Theme.of(context).textTheme.bodyMedium?.copyWith(
                  color: AppColors.textPrimary,
                  fontSize: 12,
                ),
          ),
        ],
      ),
    );
  }
}
