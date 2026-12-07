# Juliet C/C++ 1.3 test case inventory

The NIST SARD Juliet C/C++ 1.3 archive contains **64,123 cases** across
**118 CWE categories**. The counts below use one `<testcase>` element
in `C/manifest.xml` as one case. A case can contain multiple files, and
its individual functions and diagnostics are counted separately in
benchmark results. The CWE prefix of the manifest filenames identifies
the top-level folder under `C/testcases`. Nested subfolders count toward
that folder. The table counts manifest entries.

In 24 cases, at least one manifest filename has no exact match in the
archive. Those cases are included under the folder identified by their
CWE prefix.

[NIST SARD archive](https://samate.nist.gov/SARD/test-suites/112) ·
[Archive checksum and benchmark procedure](juliet-uaf.md#reproduction)

## Memory safety verification plan

The [completed use-after-free benchmark](juliet-uaf.md) provides a
459-case regression baseline. The next target is double free, followed
by invalid deallocation, null dereferences, and buffer bounds. The
counts below are the sizes of the Juliet categories planned for evaluation.

| Priority | Weakness and Juliet case count | Verification work |
| --- | --- | --- |
| 1 | CWE-416 Use-after-free (459) | **Completed.** All 459 Juliet `good`/`bad` pairs matched their expected verdicts. Retain these cases as the UAF regression baseline. |
| 2 | [CWE-415 Double free (962)](juliet-double-free.md) | **Benchmarked.** 928 of 962 case pairs matched their expected verdicts. The other 34 cases remain inconclusive or unsupported due to C++ undefined behavior outside the model. |
| 3 | CWE-762 Mismatched memory management routines (3,564), CWE-761 Free of a pointer outside the start of a buffer (576), CWE-590 Free of memory not on the heap (2,680) | Track allocation origin, release API, and the pointer's offset from the allocation base. |
| 4 | CWE-476 Null pointer dereference (348) | Represent known null pointers and carry null-check results to the access along each path. |
| 5 | CWE-126 Buffer over-read (1,452), CWE-127 Buffer under-read (2,048), CWE-124 Buffer underwrite (2,048) | Model allocation extent, pointer offset, and access width in the IR. Prove and check the bounds rule. |
| 6 | CWE-121 Stack-based buffer overflow (4,968), CWE-122 Heap-based buffer overflow (5,922) | Apply the bounds model to string copies, length calculations, and supported library calls. |
| 7 | CWE-457 Use of an uninitialized variable (948), CWE-680 Integer overflow to buffer overflow (576) | Track initialization and the effect of integer arithmetic on allocation sizes. |

For each target, record the expected and observed entry verdicts, coverage
gaps, and any regressions on the UAF baseline. CWE-401 memory leaks
are a separate track because they require tracking obligations to release
allocations.

## All test case folders

| Folder under `C/testcases` | Cases |
| --- | ---: |
| `CWE15_External_Control_of_System_or_Configuration_Setting` | 48 |
| `CWE23_Relative_Path_Traversal` | 2,400 |
| `CWE36_Absolute_Path_Traversal` | 2,400 |
| `CWE78_OS_Command_Injection` | 4,800 |
| `CWE90_LDAP_Injection` | 480 |
| `CWE114_Process_Control` | 576 |
| `CWE121_Stack_Based_Buffer_Overflow` | 4,968 |
| `CWE122_Heap_Based_Buffer_Overflow` | 5,922 |
| `CWE123_Write_What_Where_Condition` | 144 |
| `CWE124_Buffer_Underwrite` | 2,048 |
| `CWE126_Buffer_Overread` | 1,452 |
| `CWE127_Buffer_Underread` | 2,048 |
| `CWE134_Uncontrolled_Format_String` | 2,880 |
| `CWE176_Improper_Handling_of_Unicode_Encoding` | 48 |
| `CWE188_Reliance_on_Data_Memory_Layout` | 36 |
| `CWE190_Integer_Overflow` | 3,960 |
| `CWE191_Integer_Underflow` | 2,952 |
| `CWE194_Unexpected_Sign_Extension` | 1,152 |
| `CWE195_Signed_to_Unsigned_Conversion_Error` | 1,152 |
| `CWE196_Unsigned_to_Signed_Conversion_Error` | 18 |
| `CWE197_Numeric_Truncation_Error` | 864 |
| `CWE222_Truncation_of_Security_Relevant_Information` | 18 |
| `CWE223_Omission_of_Security_Relevant_Information` | 18 |
| `CWE226_Sensitive_Information_Uncleared_Before_Release` | 72 |
| `CWE242_Use_of_Inherently_Dangerous_Function` | 18 |
| `CWE244_Heap_Inspection` | 72 |
| `CWE247_Reliance_on_DNS_Lookups_in_Security_Decision` | 18 |
| `CWE252_Unchecked_Return_Value` | 630 |
| `CWE253_Incorrect_Check_of_Function_Return_Value` | 684 |
| `CWE256_Plaintext_Storage_of_Password` | 96 |
| `CWE259_Hard_Coded_Password` | 96 |
| `CWE272_Least_Privilege_Violation` | 252 |
| `CWE273_Improper_Check_for_Dropped_Privileges` | 36 |
| `CWE284_Improper_Access_Control` | 216 |
| `CWE319_Cleartext_Tx_Sensitive_Info` | 192 |
| `CWE321_Hard_Coded_Cryptographic_Key` | 96 |
| `CWE325_Missing_Required_Cryptographic_Step` | 72 |
| `CWE327_Use_Broken_Crypto` | 54 |
| `CWE328_Reversible_One_Way_Hash` | 54 |
| `CWE338_Weak_PRNG` | 18 |
| `CWE364_Signal_Handler_Race_Condition` | 18 |
| `CWE366_Race_Condition_Within_Thread` | 36 |
| `CWE367_TOC_TOU` | 36 |
| `CWE369_Divide_by_Zero` | 864 |
| `CWE377_Insecure_Temporary_File` | 144 |
| `CWE390_Error_Without_Action` | 90 |
| `CWE391_Unchecked_Error_Condition` | 54 |
| `CWE396_Catch_Generic_Exception` | 54 |
| `CWE397_Throw_Generic_Exception` | 20 |
| `CWE398_Poor_Code_Quality` | 181 |
| `CWE400_Resource_Exhaustion` | 720 |
| `CWE401_Memory_Leak` | 1,658 |
| `CWE404_Improper_Resource_Shutdown` | 384 |
| `CWE415_Double_Free` | 962 |
| `CWE416_Use_After_Free` | 459 |
| `CWE426_Untrusted_Search_Path` | 192 |
| `CWE427_Uncontrolled_Search_Path_Element` | 480 |
| `CWE440_Expected_Behavior_Violation` | 1 |
| `CWE457_Use_of_Uninitialized_Variable` | 948 |
| `CWE459_Incomplete_Cleanup` | 36 |
| `CWE464_Addition_of_Data_Structure_Sentinel` | 48 |
| `CWE467_Use_of_sizeof_on_Pointer_Type` | 54 |
| `CWE468_Incorrect_Pointer_Scaling` | 37 |
| `CWE469_Use_of_Pointer_Subtraction_to_Determine_Size` | 36 |
| `CWE475_Undefined_Behavior_for_Input_to_API` | 36 |
| `CWE476_NULL_Pointer_Dereference` | 348 |
| `CWE478_Missing_Default_Case_in_Switch` | 18 |
| `CWE479_Signal_Handler_Use_of_Non_Reentrant_Function` | 18 |
| `CWE480_Use_of_Incorrect_Operator` | 18 |
| `CWE481_Assigning_Instead_of_Comparing` | 18 |
| `CWE482_Comparing_Instead_of_Assigning` | 18 |
| `CWE483_Incorrect_Block_Delimitation` | 20 |
| `CWE484_Omitted_Break_Statement_in_Switch` | 18 |
| `CWE500_Public_Static_Field_Not_Final` | 1 |
| `CWE506_Embedded_Malicious_Code` | 158 |
| `CWE510_Trapdoor` | 70 |
| `CWE511_Logic_Time_Bomb` | 72 |
| `CWE526_Info_Exposure_Environment_Variables` | 18 |
| `CWE534_Info_Exposure_Debug_Log` | 36 |
| `CWE535_Info_Exposure_Shell_Error` | 36 |
| `CWE546_Suspicious_Comment` | 90 |
| `CWE561_Dead_Code` | 2 |
| `CWE562_Return_of_Stack_Variable_Address` | 3 |
| `CWE563_Unused_Variable` | 512 |
| `CWE570_Expression_Always_False` | 16 |
| `CWE571_Expression_Always_True` | 16 |
| `CWE587_Assignment_of_Fixed_Address_to_Pointer` | 18 |
| `CWE588_Attempt_to_Access_Child_of_Non_Structure_Pointer` | 80 |
| `CWE590_Free_Memory_Not_on_Heap` | 2,680 |
| `CWE591_Sensitive_Data_Storage_in_Improperly_Locked_Memory` | 96 |
| `CWE605_Multiple_Binds_Same_Port` | 18 |
| `CWE606_Unchecked_Loop_Condition` | 480 |
| `CWE615_Info_Exposure_by_Comment` | 18 |
| `CWE617_Reachable_Assertion` | 306 |
| `CWE620_Unverified_Password_Change` | 18 |
| `CWE665_Improper_Initialization` | 193 |
| `CWE666_Operation_on_Resource_in_Wrong_Phase_of_Lifetime` | 90 |
| `CWE667_Improper_Locking` | 18 |
| `CWE672_Operation_on_Resource_After_Expiration_or_Release` | 47 |
| `CWE674_Uncontrolled_Recursion` | 2 |
| `CWE675_Duplicate_Operations_on_Resource` | 192 |
| `CWE676_Use_of_Potentially_Dangerous_Function` | 18 |
| `CWE680_Integer_Overflow_to_Buffer_Overflow` | 576 |
| `CWE681_Incorrect_Conversion_Between_Numeric_Types` | 54 |
| `CWE685_Function_Call_With_Incorrect_Number_of_Arguments` | 18 |
| `CWE688_Function_Call_With_Incorrect_Variable_or_Reference_as_Argument` | 18 |
| `CWE690_NULL_Deref_From_Return` | 960 |
| `CWE758_Undefined_Behavior` | 581 |
| `CWE761_Free_Pointer_Not_at_Start_of_Buffer` | 576 |
| `CWE762_Mismatched_Memory_Management_Routines` | 3,564 |
| `CWE773_Missing_Reference_to_Active_File_Descriptor_or_Handle` | 144 |
| `CWE775_Missing_Release_of_File_Descriptor_or_Handle` | 144 |
| `CWE780_Use_of_RSA_Algorithm_Without_OAEP` | 18 |
| `CWE785_Path_Manipulation_Function_Without_Max_Sized_Buffer` | 18 |
| `CWE789_Uncontrolled_Mem_Alloc` | 960 |
| `CWE832_Unlock_of_Resource_That_is_Not_Locked` | 18 |
| `CWE835_Infinite_Loop` | 6 |
| `CWE843_Type_Confusion` | 80 |

## CWE-416 benchmark subset

CWE-416 has **459 cases**. The benchmark runs the `good` and `bad`
entries separately, for **918 verdicts**. See the
[coverage and Clang comparison](juliet-uaf.md#full-cwe-416-manifest-comparison).
