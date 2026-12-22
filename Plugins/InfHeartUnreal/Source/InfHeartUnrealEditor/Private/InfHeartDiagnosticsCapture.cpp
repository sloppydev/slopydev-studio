#include "InfHeartDiagnosticsCapture.h"
#include "Misc/DateTime.h"

FInfHeartDiagnosticsCapture& FInfHeartDiagnosticsCapture::Get()
{
	static FInfHeartDiagnosticsCapture Instance;
	return Instance;
}

FInfHeartDiagnosticsCapture::~FInfHeartDiagnosticsCapture()
{
	Stop();
}

void FInfHeartDiagnosticsCapture::Start()
{
	FScopeLock Lock(&Mutex);
	if (!bStarted && GLog)
	{
		GLog->AddOutputDevice(this);
		bStarted = true;
	}
}

void FInfHeartDiagnosticsCapture::Stop()
{
	FScopeLock Lock(&Mutex);
	if (bStarted)
	{
		if (GLog)
		{
			GLog->RemoveOutputDevice(this);
		}
		bStarted = false;
	}
}

void FInfHeartDiagnosticsCapture::Serialize(const TCHAR* V, ELogVerbosity::Type Verbosity, const FName& Category)
{
	if (!V || V[0] == TEXT('\0'))
	{
		return;
	}

	const int32 Rank = VerbosityToRank(Verbosity);
	// Capture Warning, Error, Fatal, and InfHeart/Blueprint/LogPython/LogPIE/LogMapCheck Display/Log messages
	const FString CatStr = Category.ToString();
	const bool bInterestingCategory =
		CatStr.StartsWith(TEXT("LogInfHeart")) ||
		CatStr.StartsWith(TEXT("LogBlueprint")) ||
		CatStr.StartsWith(TEXT("LogPython")) ||
		CatStr.StartsWith(TEXT("LogPIE")) ||
		CatStr.StartsWith(TEXT("LogPlayLevel")) ||
		CatStr.StartsWith(TEXT("LogModelContextProtocol")) ||
		CatStr.StartsWith(TEXT("LogShader")) ||
		CatStr.StartsWith(TEXT("MapCheck")) ||
		CatStr.StartsWith(TEXT("LogLiveCoding"));

	if (Rank < 2 && !bInterestingCategory)
	{
		return;
	}

	FInfHeartLogEntry Entry;
	Entry.Timestamp = FDateTime::Now().ToIso8601();
	Entry.Category = CatStr;
	Entry.Verbosity = VerbosityToString(Verbosity);
	Entry.VerbosityLevel = Rank;
	Entry.Message = FString(V).Left(1024);

	FScopeLock Lock(&Mutex);
	if (Rank >= 3)
	{
		++TotalErrors;
	}
	else if (Rank == 2)
	{
		++TotalWarnings;
	}

	if (RingBuffer.Num() >= MaxRingEntries)
	{
		RingBuffer.RemoveAt(0, RingBuffer.Num() - MaxRingEntries + 1, EAllowShrinking::No);
	}
	RingBuffer.Add(MoveTemp(Entry));
}

TArray<FInfHeartLogEntry> FInfHeartDiagnosticsCapture::GetRecentEntries(
	const FString& MinVerbosity, const FString& CategoryFilter, int32 MaxEntries) const
{
	const int32 MinRank = VerbosityNameToRank(MinVerbosity);
	const int32 ClampedMax = FMath::Clamp(MaxEntries, 1, 250);

	FScopeLock Lock(&Mutex);
	TArray<FInfHeartLogEntry> Result;
	Result.Reserve(FMath::Min(ClampedMax, RingBuffer.Num()));

	for (int32 i = RingBuffer.Num() - 1; i >= 0 && Result.Num() < ClampedMax; --i)
	{
		const FInfHeartLogEntry& Entry = RingBuffer[i];
		if (Entry.VerbosityLevel < MinRank)
		{
			continue;
		}
		if (!CategoryFilter.IsEmpty() && !Entry.Category.Contains(CategoryFilter, ESearchCase::IgnoreCase))
		{
			continue;
		}
		Result.Add(Entry);
	}

	Algo::Reverse(Result);
	return Result;
}

void FInfHeartDiagnosticsCapture::GetCounts(int32& OutErrorCount, int32& OutWarningCount) const
{
	FScopeLock Lock(&Mutex);
	OutErrorCount = TotalErrors;
	OutWarningCount = TotalWarnings;
}

void FInfHeartDiagnosticsCapture::Clear()
{
	FScopeLock Lock(&Mutex);
	RingBuffer.Reset();
	TotalErrors = 0;
	TotalWarnings = 0;
}

int32 FInfHeartDiagnosticsCapture::VerbosityToRank(ELogVerbosity::Type Verbosity)
{
	switch (Verbosity & ELogVerbosity::VerbosityMask)
	{
	case ELogVerbosity::Fatal:   return 4;
	case ELogVerbosity::Error:   return 3;
	case ELogVerbosity::Warning: return 2;
	case ELogVerbosity::Display: return 1;
	default:                     return 0;
	}
}

int32 FInfHeartDiagnosticsCapture::VerbosityNameToRank(const FString& Name)
{
	if (Name.Equals(TEXT("Fatal"), ESearchCase::IgnoreCase)) return 4;
	if (Name.Equals(TEXT("Error"), ESearchCase::IgnoreCase)) return 3;
	if (Name.Equals(TEXT("Warning"), ESearchCase::IgnoreCase)) return 2;
	if (Name.Equals(TEXT("Display"), ESearchCase::IgnoreCase)) return 1;
	return 0;
}

FString FInfHeartDiagnosticsCapture::VerbosityToString(ELogVerbosity::Type Verbosity)
{
	switch (Verbosity & ELogVerbosity::VerbosityMask)
	{
	case ELogVerbosity::Fatal:   return TEXT("Fatal");
	case ELogVerbosity::Error:   return TEXT("Error");
	case ELogVerbosity::Warning: return TEXT("Warning");
	case ELogVerbosity::Display: return TEXT("Display");
	default:                     return TEXT("Log");
	}
}
