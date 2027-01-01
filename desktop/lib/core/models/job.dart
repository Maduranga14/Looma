import 'json_helpers.dart';

enum JobStatus {
  queued('queued'),
  running('running'),
  completed('completed'),
  failed('failed'),
  cancelling('cancelling'),
  cancelled('cancelled');

  const JobStatus(this.value);
  final String value;

  static JobStatus parse(String raw) {
    for (final status in values) {
      if (status.value == raw) return status;
    }
    throw FormatException('Unknown JobStatus: $raw');
  }
}

enum JobEventType {
  jobCreated('job.created'),
  jobStarted('job.started'),
  jobProgress('job.progress'),
  jobCancellationRequested('job.cancellation_requested'),
  jobCompleted('job.completed'),
  jobFailed('job.failed'),
  jobCancelled('job.cancelled');

  const JobEventType(this.value);
  final String value;

  static JobEventType parse(String raw) {
    for (final eventType in values) {
      if (eventType.value == raw) return eventType;
    }
    throw FormatException('Unknown JobEventType: $raw');
  }
}

class Job {
  const Job({
    required this.id,
    required this.projectId,
    required this.jobType,
    required this.status,
    this.currentStage,
    required this.progress,
    required this.inputData,
    this.resultData,
    this.errorCode,
    this.errorMessage,
    required this.createdAt,
    this.startedAt,
    this.completedAt,
    required this.updatedAt,
  });

  final String id;
  final String projectId;
  final String jobType;
  final JobStatus status;
  final String? currentStage;
  final int progress;
  final Map<String, dynamic> inputData;
  final Map<String, dynamic>? resultData;
  final String? errorCode;
  final String? errorMessage;
  final DateTime createdAt;
  final DateTime? startedAt;
  final DateTime? completedAt;
  final DateTime updatedAt;

  factory Job.fromJson(Map<String, dynamic> json) {
    return Job(
      id: JsonHelpers.requireString(json, 'id'),
      projectId: JsonHelpers.requireString(json, 'project_id'),
      jobType: JsonHelpers.requireString(json, 'job_type'),
      status: JobStatus.parse(JsonHelpers.requireString(json, 'status')),
      currentStage: JsonHelpers.optionalString(json, 'current_stage'),
      progress: JsonHelpers.requireInt(json, 'progress'),
      inputData: JsonHelpers.requireMap(json, 'input_data'),
      resultData: JsonHelpers.optionalMap(json, 'result_data'),
      errorCode: JsonHelpers.optionalString(json, 'error_code'),
      errorMessage: JsonHelpers.optionalString(json, 'error_message'),
      createdAt: JsonHelpers.requireDateTime(json, 'created_at'),
      startedAt: JsonHelpers.optionalDateTime(json, 'started_at'),
      completedAt: JsonHelpers.optionalDateTime(json, 'completed_at'),
      updatedAt: JsonHelpers.requireDateTime(json, 'updated_at'),
    );
  }
}

class JobCreateRequest {
  const JobCreateRequest({
    required this.jobType,
    this.inputData = const {},
  });

  final String jobType;
  final Map<String, dynamic> inputData;

  Map<String, dynamic> toJson() => {
        'job_type': jobType,
        'input_data': inputData,
      };
}

class JobEvent {
  const JobEvent({
    required this.type,
    required this.jobId,
    required this.projectId,
    required this.status,
    this.stage,
    required this.progress,
    required this.timestamp,
  });

  final JobEventType type;
  final String jobId;
  final String projectId;
  final JobStatus status;
  final String? stage;
  final int progress;
  final DateTime timestamp;

  factory JobEvent.fromJson(Map<String, dynamic> json) {
    return JobEvent(
      type: JobEventType.parse(JsonHelpers.requireString(json, 'type')),
      jobId: JsonHelpers.requireString(json, 'job_id'),
      projectId: JsonHelpers.requireString(json, 'project_id'),
      status: JobStatus.parse(JsonHelpers.requireString(json, 'status')),
      stage: JsonHelpers.optionalString(json, 'stage'),
      progress: JsonHelpers.requireInt(json, 'progress'),
      timestamp: JsonHelpers.requireDateTime(json, 'timestamp'),
    );
  }
}
