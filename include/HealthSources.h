#pragma once
// The values the hourly health record (HealthRecord.h) reads on the clock - registered once at the start
// (main.cpp setup()). Their list, units and what each is for: docs/health_record.md.
namespace HealthSources {
    void registerAll();
}
