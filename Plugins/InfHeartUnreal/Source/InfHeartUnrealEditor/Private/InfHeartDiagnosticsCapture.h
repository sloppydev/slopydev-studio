#pragma once

#include "CoreMinimal.h"
#include "Misc/OutputDevice.h"
#include "HAL/CriticalSection.h"

struct FInfHeartLogEntry
{
	FString Timestamp;
	FString Category;
	FString Verbosity;
	int32 VerbosityLevel = 0; // 0=Log, 1=Display, 2=Warning, 3=Error, 4=Fatal
	FString Message;
};

/**
 * Thread-safe FOutputDevice attached to GLog during editor lifetime.
 * Captures warnings, errors, Blueprint compile messages, and PIE runtime diagnostics
 * into a bounded ring buffer queryable by Gemini CLI and the InfHeartOS Cockpit.
 */
class FInfHeartDiagnosticsCapture : public FOutputDevice
{
public:
	static FInfHeartDiagnosticsCapture& Get();

	void Start();
	void Stop();

	virtual void Serialize(const TCHAR* V, ELogVerbosity::Type Verbosity, const FName& Category) override;

	/** Returns recent log entries filtered by minimum verbosity ("Error", "Warning", "Display", "Log") and optional category substring. */
	TArray<FInfHeartLogEntry> GetRecentEntries(const FString& MinVerbosity, const FString& CategoryFilter, int32 MaxEntries) const;

	/** Returns total Warning and Error counts since startup (or last clear). */
	void GetCounts(int32& OutErrorCount, int32& OutWarningCount) const;

	void Clear();

private:
	FInfHeartDiagnosticsCapture() = default;
	~FInfHeartDiagnosticsCapture();

	static int32 VerbosityToRank(ELogVerbosity::Type Verbosity);
	static int32 VerbosityNameToRank(const FString& Name);
	static FString VerbosityToString(ELogVerbosity::Type Verbosity);

	static constexpr int32 MaxRingEntries = 1000;

	mutable FCriticalSection Mutex;
	TArray<FInfHeartLogEntry> RingBuffer;
	int32 TotalErrors = 0;
	int32 TotalWarnings = 0;
	bool bStarted = false;
};
